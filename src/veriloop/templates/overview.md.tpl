# Architecture Overview ($project_name)

Keep this document under 150 lines. Document high-level module responsibilities,
key data flows, and architectural boundaries enforced by `.veriloop/arch/architecture.yaml`.

## Detected Stacks
$stacks_bullets

## Modules
- `domain`: Pure business logic and entities (no infrastructure imports).
- `application`: Use cases and orchestration.
- `infrastructure`: Database, HTTP clients, external integrations.
- `shared`: Stateless cross-cutting helpers.
