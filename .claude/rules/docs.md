---
paths:
  - "media_preview_generator/**"
  - "web/**"
  - "Dockerfile"
  - "pyproject.toml"
---

# Documentation Updates

Docs say how Reprise works now. Change them in the same commit as the behaviour, and delete what stopped being true.

- **README.md**: what it does, install, first start
- **DESIGN.md**: interface rules, engine and safety gate
- **docs/reprise-api.md** and **docs/reprise-openapi.yaml**: playback and review API
- **docs/reference.md**: environment variables, container paths, webhooks, script routes
- **docs/remote-nodes.md**: helper machines
- **docs/previews-and-loudness.md**: preview pictures, HDR, loudness, Emby and Jellyfin

`tests/test_doc_links.py` checks every relative link and heading anchor.
