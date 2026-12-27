# Blackglass

Employees use their own AI tool on confidential files, and the AI sees only text the employee
approved.

**Status: hackathon prototype.** It works from end to end on one computer. Nothing has
run on Fly.io or Box yet, so do not use this with real data.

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
just demo
```

`just demo` runs the whole flow with stand-ins for Box and Fly.io, and prints what to do: open
the demo page, or connect your own AI tool. Vaults are not sealed there, so use made-up files only.

`just dev` needs the settings in [.env.example](.env.example) and prints the address of each
service. See [CONTRIBUTING.md](CONTRIBUTING.md).

### The demo page

With `BROKER_DEMO_ENABLED=true`, the broker's address shows a page where anyone can try the made-up
sample without a login or an AI tool. Each visitor gets an identity and a vault of their own, and
approves the text as an employee does. No AI is connected: the answer comes from
[demo/answer.txt](demo/answer.txt) and says so. One visitor at a time by default, because every
visitor needs a running vault. The settings are in [.env.example](.env.example).

## License

[Apache License 2.0](LICENSE)
