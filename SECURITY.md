# Security Policy

## Supported Versions

Moldy is in active pre-1.0 development. Security fixes target the latest `main`
branch only.

| Version                       | Supported          |
| ----------------------------- | ------------------ |
| `main`                        | :white_check_mark: |
| Release tags (`v0.1.x`, etc.) | :x:                |

## Reporting a Vulnerability

**Do not** open a public GitHub Issue for security problems.

Report through one of:

1. **GitHub Security Advisories** —
   <https://github.com/YooSuhwa/natural-mold/security/advisories/new>
2. **Maintainers** — if you cannot use Security Advisories, contact a
   maintainer listed in [`.github/CODEOWNERS`](.github/CODEOWNERS) or in the
   [Maintainers](README.md#maintainers) section of the README through their
   GitHub profile and ask for a private channel. Do not post vulnerability
   details in public issues, pull requests or discussions.

When reporting, please include:

- Vulnerability class (XSS, SQLi, IDOR, prompt injection, secret leakage, etc.)
- Repro steps and minimal proof-of-concept
- Affected versions / commit SHA
- Suggested fix or mitigation if you have one

We aim to:

- Acknowledge receipt within **48 hours**
- Provide an initial assessment within **7 days**
- Publish an advisory once a fix is released

## Operational Hardening (deployer-facing)

Moldy delegates LLM calls and stores user-provided credentials, so when you
deploy a fork please verify:

1. **Secrets** — never hardcode API keys; load from env vars or HashiCorp Vault
   (`hvac` integration).
2. **Encryption at rest** — Cipher V2 uses HKDF-SHA256 + AES-256-GCM for
   credential blobs. Configure `ENCRYPTION_KEYS`, keep retired keys available
   for decryption during rotation, and track the active key through
   `credentials.key_id`.
3. **Transport** — terminate HTTPS at the edge (nginx / cloud LB). The
   FastAPI app does not redirect HTTP→HTTPS by itself.
4. **Database** — enforce strong Postgres credentials and restrict network
   access. Backups should be encrypted.
5. **Authentication bootstrap** — Moldy uses JWT auth with HttpOnly cookies,
   CSRF double-submit protection, refresh-token rotation, and a `super_user`
   operator role. Disable `ALLOW_FIRST_USER_AS_ADMIN` after the first operator
   account exists in production.
6. **Public share links** — `/api/shares/{token}` is unauthenticated by
   design; consider rate-limiting (slowapi) before exposing externally.
7. **Dependencies** — keep `langchain`, `langgraph`, `deepagents`, MCP
   adapters and the Python/Node toolchain up to date.

## Acknowledgments

Thank you to everyone who reports vulnerabilities responsibly.
