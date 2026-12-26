use serde_json::{Value as V, json};
use sha2::{Digest, Sha256};
use std::collections::{BTreeMap, BTreeSet};
use std::io::{self, BufRead};
mod arithmetic;
mod compiler;
mod decision;
mod derive;
mod diagnose;
mod engine;
mod explore;
mod graph;
mod lint;
mod params;
mod plan;
mod primitives;
mod syntax;
mod types;
mod workflow;

type Res = Result<V, String>;
fn ensure(test: bool, msg: &str) -> Result<(), String> {
    if test { Ok(()) } else { Err(msg.to_owned()) }
}
fn s(v: &V) -> &str {
    v.as_str().unwrap_or_default()
}
fn arr(v: &V) -> &[V] {
    v.as_array().map_or(&[], Vec::as_slice)
}
fn obj(v: &V) -> &serde_json::Map<String, V> {
    static EMPTY: std::sync::LazyLock<serde_json::Map<String, V>> =
        std::sync::LazyLock::new(serde_json::Map::new);
    v.as_object().unwrap_or(&EMPTY)
}
fn digest(v: &V) -> String {
    format!("{:x}", Sha256::digest(serde_json::to_vec(v).unwrap()))
}
fn run(r: &V) -> Res {
    match s(&r["op"]) {
        "benchmark" => benchmark(r),
        "validatePath" => graph::path(r),
        "replan" => derive::replan(r),
        "scenarioParse" => match syntax::suite(s(&r["source"])) {
            Ok(found) => Ok(found),
            Err(p) => Ok(diagnose::report(r, &[p])),
        },
        "expand" => {
            let source = s(&r["source"]);
            let expanded = syntax::expand(source)?;
            Ok(
                json!({"template":expanded.is_some(), "source":expanded.as_deref().unwrap_or(source)}),
            )
        }
        "compile" => compiler::compile(r),
        "verifyGraph" => compiler::verify(r),
        "compare" => decision::compare(r),
        "plan" => plan::review(r),
        "planUndo" => plan::undo(r),
        "builtins" => {
            Ok(json!({"builtins":compiler::BUILTINS.map(|(n, _, detail)| json!([n, detail]))}))
        }
        "parse" => {
            let source = s(&r["source"]);
            match syntax::parse(s(&r["module"]), source, s(&r["file"]), &r["includes"]) {
                Ok(ast) => Ok(ast),
                Err(problems) => Ok(diagnose::report(r, &problems)),
            }
        }
        _ => engine::run(r),
    }
}
fn main() {
    for line in io::stdin().lock().lines().map_while(Result::ok) {
        let result = serde_json::from_str(&line)
            .map_err(|_| "INVALID_JSON".to_owned())
            .and_then(|r| run(&r));
        match result {
            Ok(v) => println!("{v}"),
            Err(e) => println!("{}", json!({"error":e})),
        }
    }
}

fn benchmark(r: &V) -> Res {
    use std::time::Instant;
    let request = &r["request"];
    let count = match s(&request["op"]) {
        "compile" => 100,
        "authorize" => 10000,
        _ => return Err("BENCHMARK".into()),
    };
    for _ in 0..8 {
        std::hint::black_box(run(request)?);
    }
    let mut samples = Vec::with_capacity(count);
    for _ in 0..count {
        let start = Instant::now();
        std::hint::black_box(run(request)?);
        samples.push(start.elapsed().as_nanos() as u64);
    }
    Ok(json!({"samples":samples}))
}

#[cfg(test)]
mod tests {
    use super::*;
    fn parsed(source: &str) -> V {
        syntax::parse("unit", source, "test", &V::Null)
            .ok()
            .unwrap()
    }
    #[test]
    fn literals_canonicalize_exactly_and_reject_overflow_or_excess_precision() {
        for (input, canonical) in [
            ("$1.2300", "1.23"),
            ("-0.00", "0"),
            ("30m", "1800000"),
            ("-9223372036854775808", "-9223372036854775808"),
        ] {
            assert_eq!(syntax::literal(input).unwrap()[2], canonical)
        }
        for invalid in [
            "$1.001",
            "1.0000000000000000001",
            "9223372036854775807d",
            "0ms",
        ] {
            assert!(syntax::literal(invalid).is_err())
        }
    }
    #[test]
    fn canonical_vectors_match_published_bytes_and_digests() {
        let f: V =
            serde_json::from_str(include_str!("../fixtures/YODEL-v1-Canonical-Fixtures.json"))
                .unwrap();
        for item in arr(&f["codec"]) {
            assert_eq!(item["value"].to_string(), item["canonicalUtf8"]);
            assert_eq!(digest(&item["value"]), item["sha256"]);
        }
    }
    #[test]
    fn source_spans_count_utf8_bytes_after_a_multibyte_comment() {
        let source = "// é\r\nconst A = $3";
        let ast = parsed(source);
        assert_eq!(ast["sourceMap"]["unit.A"]["start"], "7");
        assert_eq!(ast["sourceMap"]["unit.A"]["end"], source.len().to_string());
    }
    const PLAIN: &str = "claim A(b: B) { suppress 1h }\nclaim C(d: D) { suppress 1h }";
    #[test]
    fn comments_between_any_tokens_leave_declarations_unchanged() {
        let plain = parsed(PLAIN);
        for note in [
            "// line\n",
            "/* inline */",
            "/**/",
            "/***/",
            "/** Doc.\r\n * é * / \"quoted\" // {\n **/",
        ] {
            let source = format!("{note}{}{note}", PLAIN.replace(' ', &format!(" {note}")));
            let ast = parsed(&source);
            assert_eq!(ast["decls"], plain["decls"], "{note}");
        }
    }
    #[test]
    fn long_comments_do_not_count_toward_token_limits() {
        for note in [
            format!("/*{}*/", "x".repeat(9000)),
            format!("//{}\n", "x".repeat(9000)),
            "/**/".repeat(33000),
        ] {
            assert!(syntax::parse("unit", &(note + PLAIN), "test", &V::Null).is_ok());
        }
    }
    #[test]
    fn block_comment_separates_adjacent_words() {
        let source = "const/* gap */A = $3";
        assert!(syntax::parse("unit", source, "test", &V::Null).is_ok());
    }
    #[test]
    fn comment_markers_inside_strings_stay_literal_text() {
        let source = r#"function P(a: A) { a.b == "/* x */ // y" }"#;
        let ast = parsed(source);
        assert!(ast["decls"].to_string().contains("/* x */ // y"));
    }
    #[test]
    fn malformed_block_comments_report_their_byte_offset() {
        for (note, error) in [
            ("/* open", "UNTERMINATED_COMMENT at 59"),
            ("/*/", "UNTERMINATED_COMMENT at 59"),
            ("*/", "TOKEN at 59"),
            ("/* outer /* inner */ */", "TOKEN at 80"),
        ] {
            let source = format!("{PLAIN}{note}");
            let problem = &syntax::parse("unit", &source, "test", &V::Null)
                .err()
                .unwrap()[0];
            let at = problem.at.unwrap().0;
            assert_eq!(format!("{} at {at}", problem.text), error);
        }
    }
}
