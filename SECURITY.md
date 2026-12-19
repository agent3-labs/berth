# Security

Berth deploys to your servers, holds their secrets and answers hooks from the
internet, so a flaw in it matters.

## Reporting a vulnerability

Please do not open a public issue for a security problem. Report it privately
through the vulnerability reporting form on GitHub: the Security tab of the
repository, then "Report a vulnerability". Say what the problem is, how to
reproduce it, and which commit you saw it in.

## What is and is not in scope

In scope: anything that lets someone deploy, update or read status without the
right token; lets one app's hook token act on another app; gets past
`CODE_SERVER_ALLOWED_RANGES`; or puts a secret from `berth.env` or an app's
`.env` somewhere it should not be.

Out of scope: Docker, Traefik and code-server themselves (report to those
projects), and what a person who already has a shell on the manager can do.
