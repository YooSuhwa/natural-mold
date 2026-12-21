# Login

A user signs in with email and password on `/login`. Wrong credentials show an inline
error and keep the user on `/login`. After login the user opens the personalized dashboard
from the main conversation using **More → My agents**.

## Sub-features

- `login-reject` wrong password shows `이메일 또는 비밀번호가 올바르지 않습니다` and stays on `/login`.
- `login-success` valid credentials redirect to `/` with the main conversation heading.
  **더보기 → 내 에이전트** opens `/agents` with the personalized greeting.
- `login-session` the session cookie authenticates `/api/auth/me` afterwards.
- `register` (not scripted yet) `/register` sign-up form with `가입하기`, then the onboarding dialog.

## How to get to it (user POV)

- Open any page while logged out → redirected to `/login`.
- Open `/login` directly.

## Driving it with verify-moldy

Preconditions:

- Baseline run healthy. Journey runs logged out (`options.loggedOut = true`).

- **Open login.** `page.goto('/login')`. `#login-email` and `#login-password` are visible.
- **Reject.** Fill the seed email and a wrong password, click button `로그인` (exact). Text
  `이메일 또는 비밀번호가 올바르지 않습니다` appears; URL still `/login`.
- **Succeed.** Fill the seed password and click `로그인`. Check the main conversation heading,
  open `더보기` and verify that the expanded menu offers `내 에이전트` at `/agents`.
  Select it and check the seeded display name on the dashboard and the company and team
  in the sidebar for the selected language.
- **Second view.** `GET /api/auth/me` returns the email and display name from `state.env`.
- **Run it.** `node .agents/skills/verify-moldy/scripts/drive.mjs auth-login`.

## Gotchas

- `RATE_LIMIT_ENABLED=false` in the verify stack; repeated wrong passwords in a real
  deployment trigger lockout (`users` lockout columns) — do not port this journey there.
