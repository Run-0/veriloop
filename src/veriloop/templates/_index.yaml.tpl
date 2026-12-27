version: 1
scopes:
  - id: cross-layer-contracts
    paths: ["src/api/**", "src/dto/**", "frontend/src/types/**", "db/migrations/**", "**/*.sql"]
    rule_files:
      - ".veriloop/rules/cross-layer-contracts.md"
    pitfall_tags: ["contract", "schema", "truncation", "serialization"]
