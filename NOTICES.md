# Third-Party Notices

This file records third-party code, data, assets, and dependency license notes
that are relevant to distributing Moldy (`natural-mold`). Moldy's own source is
licensed under the MIT License; third-party materials remain under their
respective licenses.

This notice is not legal advice. For dependency-level details, inspect
`backend/pyproject.toml`, `backend/uv.lock`, `frontend/package.json`, and
`bun.lock`.

---

## Included Code And Assets

| Material | Location | Source | License |
|---|---|---|---|
| AgentPrism UI components | `frontend/src/components/agent-prism/` | Evil Martians AgentPrism UI components | MIT |
| Pretendard variable font | `frontend/src/app/fonts/PretendardVariable.woff2` | Pretendard by Kil Hyung-jin (`orioncactus/pretendard`) | SIL Open Font License 1.1 |
| SkillEvaluator 1.5.0 rule engine | `backend/vendor/skillevaluator-1.5.0/` | NVIDIA | Apache-2.0 |

### SkillEvaluator

Moldy bundles a subset of the unmodified SkillEvaluator 1.5.0 wheel.
Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.

- [Distribution](https://pypi.org/project/skillevaluator/1.5.0/#files)
- [Checksums](backend/vendor/skillevaluator-1.5.0/SHA256SUMS)
- [LICENSE](backend/vendor/skillevaluator-1.5.0/skillevaluator-1.5.0.dist-info/licenses/LICENSE)
- [NOTICE](backend/vendor/skillevaluator-1.5.0/skillevaluator-1.5.0.dist-info/licenses/NOTICE)
- [Third-party notices](backend/vendor/skillevaluator-1.5.0/skillevaluator-1.5.0.dist-info/licenses/THIRD_PARTY_NOTICES.md)

### AgentPrism

`frontend/src/components/agent-prism/` includes MIT-licensed AgentPrism UI
component code.
Copyright (c) 2025 Evil Martians, Yuri Mikhin, Ivan Eltsov, Gleb Stroganov,
Kirill Yakovenko.

- <https://github.com/evilmartians/agent-prism>
- <https://github.com/evilmartians/agent-prism/blob/main/LICENSE>

### Pretendard

`frontend/src/app/fonts/PretendardVariable.woff2` is licensed under the SIL Open
Font License, Version 1.1. Reserved font name: "Pretendard".
Copyright (c) 2021, Kil Hyung-jin.

- <https://github.com/orioncactus/pretendard>
- <https://github.com/orioncactus/pretendard/blob/main/LICENSE>

## Dependency License Notes

The following packages are not vendored Moldy source, but are notable because
their licenses may require notice or distribution care when bundled in release
artifacts.

| Package / family | Used by | License note | Distribution note |
|---|---|---|---|
| `psycopg`, `psycopg-pool`, `psycopg-binary` | LangGraph Postgres checkpointer / backend runtime | LGPL-3.0-only | Required for current Postgres checkpointer path. Keep license notices when distributing backend bundles or containers. |
| `certifi` | outbound TLS verification via backend HTTP clients | MPL-2.0 | Directly imported in backend TLS setup and also pulled transitively by HTTP clients. |
| [`meteorjson`](https://github.com/trailofbits/meteorjson) | Backend event streams and checkpoint data | MPL-2.0 AND (Apache-2.0 OR MIT) | Direct dependency. The distribution includes the license texts for the project and its upstream components. |
