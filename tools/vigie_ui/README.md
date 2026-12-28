# Vigie UI

Vigie's panel without Home Assistant, on a generated week of a demo house: for working on the panel, and for a
hosted demo.

```bash
uv run tools/vigie_ui/serve.py              # http://127.0.0.1:4014 (?moment=alarm, ?view=tools, ?view=tools&cameras=7, &lang=fr)
uv run tools/vigie_ui/serve.py --out site/  # the same as static files
uv run tools/vigie_ui/screenshots.py        # the docs' screenshots, from the running demo
```

How it works and what each file is: [Working on the panel](../../custom_components/vigie_alarm/docs/development.md#working-on-the-panel).
