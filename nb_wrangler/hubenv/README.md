## Persistent Platform Environments (hubenv)

`hubenv` is the nb-wrangler CLI for managing persistent Jupyter environments
directly on the science platforms (or anywhere else). It builds **live
environments** with mamba, tracks them with a **shelf spec** in the pantry
(`$NBW_PANTRY`, default `$HOME/.nbw-pantry`), and can package them as restorable
archives ("cans") so they travel across machines and sessions.  Live, ephemeral
storage lives under `$NBW_ROOT` (default `$HOME/.nbw-live`).

Top-level verbs:

```bash
hubenv create …                      # seed a live env from requirements / mamba spec / wrangler spec / existing env
hubenv save NAME / hubenv restore NAME   # archive a live env (can) / restore it elsewhere
hubenv ensure NAME                   # idempotent restore (no-op if already live)
hubenv ls / hubenv info NAME / hubenv status / hubenv doctor
hubenv install NAME PKG / hubenv uninstall NAME PKG / hubenv relock NAME
hubenv register NAME / hubenv unregister NAME
hubenv activate NAME / hubenv deactivate    # eval-able shell snippets
hubenv var ls|add|rm                 # environment variables on a shelf spec
hubenv data ls|download|unpack|pack|clean
hubenv export / hubenv completions
```

A shelf created by `hubenv` is a *full nbw wrangler spec*, so the same environment
can be reproduced with `nbw <shelf-spec> --curate` / `--reinstall` as well.  `nbw`
and `hubenv` deliberately share one spec schema and identical shelf naming; see
[Names and how they are related](docs/naming.md).

For a full walkthrough see the [hubenv HOWTO](docs/hubenv-howto.md).
