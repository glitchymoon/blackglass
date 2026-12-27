# Blackglass

Employees use their own AI tool on confidential files, and the AI sees only text the employee
approved.

**Status: hackathon prototype.** The broker's parts are built and joined; the vault's are being
joined. Nothing has run on Fly.io or Box yet, so do not use this with real data.

## Design

Two services, deployed separately, sharing only an API contract:

- **broker**: the endpoint the AI tool talks to. It handles login, fetches the file, and creates
  and destroys vaults. It never opens document text.
- **vault**: sealed, one per session. It masks sensitive values, shows the employee the exact
  text to approve, and restores the real names in the answer.

## Quick start

Needs [uv](https://docs.astral.sh/uv/), [just](https://just.systems),
[Lefthook](https://lefthook.dev) and [Gitleaks](https://gitleaks.io):

```sh
brew install uv just lefthook gitleaks
just setup
just check
just dev
```

`just dev` needs the settings in [.env.example](.env.example) and prints the address of each
service. See [CONTRIBUTING.md](CONTRIBUTING.md).

## License

[Apache License 2.0](LICENSE)
