# Linebind Extensions Marketplace Registry

Official public registry for community and vendor [Linebind](https://linebind.com) extensions (`linebind/v1`).

Extensions merged into `extensions/` are automatically verified, packaged into deterministic `.lbext` archives, hashed with SHA-256, and published to the Linebind Marketplace catalog at `https://releases.linebind.com/extensions/index.json`.

---

## Submit an Extension in 3 Steps

### 1. Build & Verify Locally
Scaffold, build, and test your extension using the [Linebind Extension SDK](https://github.com/benteigland11/linebind-extension-sdk). Before opening a PR, run the strict verifier with mock-host smoke testing and confirm **zero errors and zero warnings**:

```bash
python3 /path/to/linebind-extension-sdk/verify_extension.py ./extensions/<publisher.slug> --smoke --strict
```

### 2. Open a Pull Request
Fork this repository and add your extension under `extensions/<publisher.slug>/`:

```text
extensions/
  acme.sheet-audit/
    linebind-extension.json   # Extension manifest (schemaVersion: 1)
    extension.lua             # Entry script (omit for declarative packs)
    README.md                 # Marketplace preview (<= 16 KB)
```

Open a pull request against `main`. GitHub Actions will automatically run `verify_extension.py --smoke --strict` and dry-run `.lbext` catalog packaging.

### 3. Merge → Auto-Publish (~5 Minutes)
Once a maintainer reviews and merges your PR into `main`, GitHub Actions automatically builds deterministic `.lbext` packages, updates `index.json` and `SHA256SUMS.txt`, and publishes them to Cloudflare R2 (`https://releases.linebind.com/extensions/`) within ~5 minutes.

---

## Submission Rules

- **Prefer Lua or Declarative runtimes:** `lua` and `declarative` extensions run sandboxed with zero external runtime dependencies and are strongly preferred for public Marketplace listings.
- **Unique, non-reserved ID:** Use `<publisher>.<slug>` (for example, `acme.sheet-audit`) matching your folder name under `extensions/`. The `linebind.*` namespace is reserved for first-party extensions.
- **Declare `engines.linebind`:** Include `"engines": { "linebind": ">=0.1.0" }` in `linebind-extension.json` (recommended/required for forward compatibility so older Linebind hosts show a clean upgrade prompt instead of failing at runtime).
- **Bump SemVer on every update:** Marketplace `.lbext` archives are immutable and cached long-term. Always increment `"version"` (`MAJOR.MINOR.PATCH`) when shipping changes; never reuse a published version.
- **Zero embedded PDF scripts & local-first privacy:** Extensions must never inject PDF scripts (`/JS`, `/JavaScript`, `/Launch`), must never upload user documents, and must request least-privilege `permissions` only.
- **Free Viewer `-32003` resilience:** If your extension calls write-gated RPCs (such as creating markups or saving), handle error code `-32003` gracefully with a calm user notification so Free Viewer users never hit unhandled errors.

---

## Repository Layout

- [`extensions/`](extensions/) — Published extensions, one directory per `<publisher>.<slug>`.
- [`scripts/build_extension_catalog.py`](scripts/build_extension_catalog.py) — Standalone deterministic `.lbext` packager and Cloudflare R2 catalog publisher.
- [`.github/workflows/pr-check.yml`](.github/workflows/pr-check.yml) — PR verification gate (`verify_extension.py --smoke --strict` + packaging dry-run).
- [`.github/workflows/publish.yml`](.github/workflows/publish.yml) — Automated catalog publish workflow on `main`.
- [`CONTRIBUTING.md`](CONTRIBUTING.md) — Detailed submission checklist, local dry-run commands, and maintainer notes.
- [`LICENSE`](LICENSE) — MIT License for registry tooling and templates.
