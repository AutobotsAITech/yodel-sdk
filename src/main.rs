use serde_json::{Value as V, json};
use sha2::{Digest, Sha256};
use std::collections::{BTreeMap, BTreeSet};
use std::io::{self, BufRead};
mod compiler;
mod engine;
mod graph;
mod primitives;
mod syntax;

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
        "testParse" => syntax::test(s(&r["source"])),
        "compile" => compiler::compile(r),
        "parse" => syntax::parse(s(&r["module"]), s(&r["source"]), s(&r["file"])),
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
    #[test]
    fn exact_literals() {
        for (input, canonical) in [
            ("$1.2300", "1.23"),
            ("-0.00", "0"),
            ("30m", "1800000"),
            ("-9223372036854775808", "-9223372036854775808"),
        ] {
            assert_eq!(syntax::literal(input).unwrap()[2], canonical)
        }
        for invalid in ["$1.0000000000000000001", "9223372036854775807d", "0ms"] {
            assert!(syntax::literal(invalid).is_err())
        }
    }
    #[test]
    fn canonical_vectors() {
        let f: V =
            serde_json::from_str(include_str!("../fixtures/YODEL-v1-Canonical-Fixtures.json"))
                .unwrap();
        for item in arr(&f["codec"]) {
            assert_eq!(item["value"].to_string(), item["canonicalUtf8"]);
            assert_eq!(digest(&item["value"]), item["sha256"]);
        }
    }
    #[test]
    fn parses_utf8_byte_spans() {
        let source = "// é\r\nconnector A { manifest B }";
        let ast = syntax::parse("unit", source, "test").unwrap();
        assert_eq!(ast["sourceMap"]["unit.A"]["start"], "7");
        assert_eq!(ast["sourceMap"]["unit.A"]["end"], source.len().to_string());
    }
}
