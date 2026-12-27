# Blackglass

Employees use their own AI tool on confidential files, and the AI sees only text the employee
approved.

**Status: hackathon prototype.** It works from end to end on one computer. Nothing has
run on Fly.io or Box yet, so do not use this with real data.

## Design

Two services, deployed separately, sharing only an API contract:

- **broker**: the endpoint the AI tool talks to. It handles login, fetches the file, and creates
  and destroys vaults. It never opens document text, except to check that an upload to the demo
  page is plain text.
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

With `BROKER_DEMO_UPLOAD_ENABLED=true` as well, visitors can also upload a `.txt` file of up to
100 KB. The broker passes it from memory to a new vault and never stores it. The vault finds amounts,
addresses, numbers and passwords by itself, and most names. A listed name is always hidden, so the
form has room for ten.
The answer is a fixed template that names a few placeholders of the approved text. **Keep this off in deployment until the
[Fly.io checks](docs/fly-checks.md) have proved that vaults are sealed.** `just demo` turns it on,
because everything stays on your computer there.

## Finding names

Run `just name-model` once per computer. It downloads
[GLiNER small v2.5](https://huggingface.co/gliner-community/gliner_small-v2.5) (Apache-2.0) and makes
the two files a vault needs, about 370 MB. `just demo` then uses them, and nothing goes online after
that. Without them, only simple rules look for names, and the review page warns about it.

In made-up English documents it hides about 98 in 100 names of people and 97 in 100 of companies, so
the employee must still read the text. `tests/vault/names` measures this, and is skipped where the
model is missing, which includes GitHub's checks.

## License

[Apache License 2.0](LICENSE)
