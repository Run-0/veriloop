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
      - uses: actions/checkout@v6
        with:
          fetch-depth: 0

      - uses: Run-0/veriloop@v0 # or pin exact release tag: Run-0/veriloop@v0.2.1
        with:
          mode: full
          base: origin/${{ github.base_ref }}
          sarif: .veriloop/reports/guardrail.sarif
          upload-sarif: "true"
