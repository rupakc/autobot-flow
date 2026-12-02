# Security policy

autobot-flow is pre-1.0 software; the API and config format may still change. Security fixes land in
the latest release on PyPI, so run a current version. See also the limits and threat model on the
[Security and limits wiki page](https://github.com/rupakc/autobot-flow/wiki/Security-and-Limits).

## Reporting a vulnerability

Please do not open a public issue for a security problem. Report it privately through GitHub's
private vulnerability reporting at
<https://github.com/rupakc/autobot-flow/security/advisories/new> (or open the repository's
**Security** tab and choose **Report a vulnerability**). If that option is not available, open a
public issue that asks for a private contact, and leave the details out of it.

Include what you found, how to reproduce it and which version or commit you used. You can expect
an acknowledgement within a few days. Fixes ship in a normal release and are noted in the
changelog.

## Scope

In scope: the code in this repository, including the `serve` HTTP service, the command/code sandbox,
and the tool-gating and authority code. Out of scope: problems in third-party services, in the models
or MCP servers you connect, or in workflows that users build with the library.
