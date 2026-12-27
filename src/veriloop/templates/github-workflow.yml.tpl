name: Veriloop Guardrails

on:
  pull_request:
    types: [opened, synchronize, reopened]

permissions:
  contents: read
  security-events: write

jobs:
  guardrails:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
        with:
          fetch-depth: 0

      - uses: veriloop-dev/veriloop@v0.1.0
        with:
          mode: full
          base: origin/${{ github.base_ref }}
          sarif: .veriloop/reports/guardrail.sarif
