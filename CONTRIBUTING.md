# Contributing to the Linebind Extensions Marketplace Registry

Thank you for contributing an extension to the public Linebind Marketplace!

---

## Pre-Submission Checklist

Before opening a pull request, verify every item below:

- [ ] **Directory matches extension ID:** Place your extension at `extensions/<id>/` where `<id>` is `<publisher>.<slug>` (e.g. `extensions/acme.sheet-audit/`). Do not use the reserved `linebind.*` prefix.
- [ ] **Dotted contribution IDs:** Every command and view ID in `linebind-extension.json` starts with `<extension-id>.` (e.g. `acme.sheet-audit.run`).
- [ ] **Runtime choice:** Prefer `"runtime": "lua"` or `"runtime": "declarative"` (sandboxed, zero-install).
- [ ] **SemVer & `engines.linebind`:**
  - Set `"version": "X.Y.Z"`. On updates, always bump the version—published `.lbext` packages are immutable.
  - Set `"engines": { "linebind": ">=0.1.0" }` (supports `>=X.Y.Z`, `^X.Y.Z`, or exact `X.Y.Z`).
- [ ] **Least-privilege permissions:** Declare only the exact permission tokens your extension uses.
- [ ] **Security & privacy:** Never embed PDF scripts (`/JS`, `/JavaScript`, `/Launch`), never phone home or upload user PDFs, and never include symlinks or path traversal outside your extension folder.
- [ ] **Free Viewer `-32003` handling:** Any extension that invokes write-gated RPCs must catch JSON-RPC error `-32003` and display a calm notification.
- [ ] **Concise `README.md` (<= 16 KB):** Include `extensions/<id>/README.md`; Linebind renders it as the Marketplace preview before install.
- [ ] **Clean package contents:** Do not commit `.DS_Store`, `__pycache__/`, `*.pyc`, `node_modules/`, `.venv/`, or pre-built `.lbext` files.
- [ ] **Desktop smoke test:** Verify in Linebind Desktop on a real PDF (Command Palette, narrow Activity Rail width, Free Viewer mode, and Extension Output Log with zero errors).

---

## Local Verification & Packaging Dry-Run

1. Clone or reference [benteigland11/linebind-extension-sdk](https://github.com/benteigland11/linebind-extension-sdk) and run the strict verifier:

   ```bash
   python3 /path/to/linebind-extension-sdk/verify_extension.py extensions/<publisher.slug> --smoke --strict
   ```

2. Dry-run the standalone catalog builder to verify deterministic `.lbext` packaging and `index.json` generation:

   ```bash
   python3 scripts/build_extension_catalog.py \
     --source extensions \
     --out dist/extensions \
     --schema /path/to/linebind-extension-sdk/linebind-extension.schema.json
   ```

   Inspect `dist/extensions/index.json`, `dist/extensions/SHA256SUMS.txt`, and `dist/extensions/packages/`. Do not commit `dist/`.

---

## Updating an Existing Extension

1. Edit your files under `extensions/<publisher.slug>/`.
2. Bump `"version"` in `linebind-extension.json` following SemVer (`MAJOR.MINOR.PATCH`).
3. Re-run `verify_extension.py extensions/<publisher.slug> --smoke --strict` and the catalog dry-run.
4. Open a PR summarizing the changes since the previous version.

---

## Maintainer CI Configuration

The GitHub Actions workflows in [`.github/workflows/`](.github/workflows/) use:

- **Repository Secrets** (for `publish.yml` Cloudflare R2 upload):
  - `CLOUDFLARE_API_TOKEN` — Scoped R2 object write token for the `linebind-releases` bucket.
  - `CLOUDFLARE_ACCOUNT_ID` — Cloudflare account ID owning the R2 bucket.
- **Optional Repository Variable** (for both `pr-check.yml` and `publish.yml`):
  - `LINEBIND_SDK_REPO` — Overrides the SDK repository cloned for `verify_extension.py` and `linebind-extension.schema.json` (defaults to `benteigland11/linebind-extension-sdk`).
