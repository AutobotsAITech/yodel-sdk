# Security policy

## Supported versions

Security fixes go into the latest release on `main`. Older versions are not
patched.

## Reporting a vulnerability

Do not open a public issue, pull request or discussion for a suspected
vulnerability.

Report it privately through GitHub's
[private vulnerability reporting](https://docs.github.com/en/code-security/security-advisories/guidance-on-reporting-and-writing-information-about-vulnerabilities/privately-reporting-a-security-vulnerability):
open the repository's **Security** tab and choose **Report a vulnerability**.

Include:

* the affected version or commit;
* the component (compiler, evaluator, SDK, host gateway, migrations or tooling);
* a minimal reproduction using synthetic data only; and
* the impact you observed, such as an action admitted without approval, a
  duplicate effect, or a tenant isolation failure.

Leave credentials, personal data and customer records out of reports, logs
and fixtures.

We aim to acknowledge a report within five business days and will keep you
informed until it is resolved. We credit reporters in the advisory unless you
ask us not to.

## Scope

The [hosted pilot](HOSTED.md) can reach a configured HTTPS service. Use a
local test service for reproductions. Policy bypasses, authorization or
approval gaps, replay and duplicate-effect bugs, tenant isolation failures, and
issues in the release tooling are all in scope. Problems in third-party
dependencies should go to their maintainers, though we want to hear about
them if YODEL's use of a dependency makes them exploitable.
