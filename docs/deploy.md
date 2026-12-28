# Putting the demo on Fly.io

`scripts/deploy.py` runs the demo on Fly.io Sprites: the broker (`bg-broker`), the vault template
(`bg-v-template`), and one more Sprite for each open vault (`bg-v-s-*`). Use made-up files only.

You need `flyctl`, logged in. The token below works for a week, and so does the demo.

```sh
export SPRITES_TOKEN="$(flyctl tokens create sprites --org ORG --name blackglass-demo --expiry 168h)"
uv run python scripts/deploy.py up      # replaces an earlier one, in under a minute
uv run python scripts/deploy.py status
uv run python scripts/deploy.py down    # deletes everything above, and says when nothing is left
```

`up` prints the address and writes a new employee login to `~/.config/blackglass/demo-login.txt`.

**It costs money until `down`**: the broker never sleeps, because it has to delete old vaults. If it
is stopped any other way, open vaults stay until it starts again or you run `down`. After the
week it can no longer delete vaults either, but still costs money: run `down` with a new token.
`down` deletes every Sprite of the organization named `bg-broker` or `bg-v-*`.

- **Box:** the sample button and MCP fetches need it, uploads do not. Set `BROKER_BOX_API_URL` (the
  address of the connector's gateway) and `BROKER_BOX_FOLDER_ID` before `up`, which refuses to start
  without them. For a demo with uploads only, set `NO_BOX=1` instead. The connector may admit only
  `bg-broker`: one that admits a vault is a way out of it.
- **Models:** `up` installs llama.cpp and Qwen3.5 4B (a 3 GB download) in the template, and copies
  the name model from `~/.cache/blackglass/name-model` (run `just name-model` first, or set
  `NAME_MODEL_FOLDER`). Each vault starts the clue model and waits up to 50 seconds for it to load
  before it opens. `NO_MODELS=1` skips both, and vaults then use fixed rules.
- **What is allowed in:** browsers reach vaults through the one service grant `vault-public`. The
  broker's own token works only on Sprites named `bg-v-*`. Whoever steals it could still delete the
  template or start a Sprite that is not sealed.
- **After any change to grants or connectors**, run `uv run python -m scripts.fly separate`.
