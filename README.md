<div align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="logo/scelo-dark.svg" />
    <img src="logo/scelo-light.svg" alt="Scelo" width="140" />
  </picture>

# Scelo

**Soft data → Tools → Hard data.**

A desktop workbench for actuaries who want AI-assisted analysis
without sending client data to a cloud.

</div>

---

## What Scelo is

The mark says what the system is: three nodes on one axis.

| | What |
|:---:|---|
| **Soft data** | What you cannot easily see or decide on. Raw inputs, fuzzy signals, uncommitted material. |
| **Tools / brain layer** | The statistical and actuarial models that focus soft into hard. The audit trail lives here. |
| **Hard data** | Board-pack-ready numbers — defensible, reproducible, traceable. |

The pipeline is one-way: soft never writes to hard directly, hard
never reads from soft. The tools layer is the only path between them.

## Download

Python + R and the IA actuarial stack are bundled, so everything runs offline
once installed.

**Ubuntu 22.04 / 24.04 — recommended.** The signed, auto-updating apt
repository:

```bash
curl -1sLf 'https://dl.cloudsmith.io/public/intelligentactuaries/scelo/setup.deb.sh' | sudo -E bash
sudo apt install scelo-ide
```

The repository is published for `jammy` and `noble`. On **24.10+ or Debian**,
pin the suite — otherwise apt configures your own codename, finds an empty
index, and reports "Unable to locate package":

```bash
curl -1sLf 'https://dl.cloudsmith.io/public/intelligentactuaries/scelo/setup.deb.sh' \
  | sudo -E distro=ubuntu codename=noble bash
```

Rather not pipe a script into a root shell? The
[Linux install guide](https://docs.intelligentactuaries.com/scelo/installation/linux/)
has the same repo as a deb822 `.sources` entry.

**Everything else** is on the
[**Releases tab**](https://github.com/intelligentactuaries/scelo/releases):
the `.AppImage` and `.deb` for Linux, the `.exe` for Windows, and from 0.2.0 a
`.dmg` for **Apple Silicon Macs** (macOS 14+; there is no Intel build). The
platforms are not always in lockstep, so each release lists the installers it
carries, and the [downloads page](https://intelligentactuaries.com/scelo)
always links each platform's newest build. To build one yourself, see
[INSTALL-WINDOWS-MACOS.md](INSTALL-WINDOWS-MACOS.md).

Caveats worth knowing before you download:

- **Not code-signed yet** — Windows SmartScreen warns on first launch
  (**More info → Run anyway**). On macOS, clear the download's quarantine flag
  once: `xattr -dr com.apple.quarantine "/Applications/Scelo IDE.app"` (or use
  **Open Anyway** in Privacy & Security; steps in the
  [install guide](https://docs.intelligentactuaries.com/scelo/installation/windows-macos/)).
- **R on Linux needs Ubuntu 24.04.** The bundled R is Ubuntu 24.04's, repacked,
  and loads its system libraries (a default `apt install` pulls them in via the
  recommended `r-base-core`). On 22.04 everything but the R bridges works.
- **The AppImage needs FUSE 2** on Ubuntu 22.04+, which is no longer installed
  by default. `chmod +x` it, and if it exits on a `libfuse.so.2` error run
  `sudo apt install libfuse2t64`. The apt and `.deb` routes don't need it.
- **Auto-update works on Linux only.** No release ships a `latest.yml` or
  `latest-mac.yml`, so electron-updater has nothing to poll on Windows or macOS;
  reinstall from Releases.
  apt installs update normally with the rest of your system.

## What's in this repository

| Path | What |
|---|---|
| [`apps/scelo-ide/`](apps/scelo-ide/) | The Electron desktop wrapper. Bundles Python 3.13 + R 4.3 + Pyright + R-LSP + ripgrep + git plumbing. Owns OS-touching surfaces (file I/O, exec, terminal, dataset downloads, OS keychain, auto-update). |
| [`apps/swarm/`](apps/swarm/) | The swarm — a Bun + React decision-support cockpit: a stratified 192-agent council + 1000-agent society simulator over a WMTR forecast. Scelo's "Convene council" / "simulate from scenario" call its API and the swarm panel embeds its UI. **Bundled into Scelo IDE**: the installer ships it as a compiled server + built client and the IDE starts it with the app (loopback :3010) and stops it on quit; `bun run dev:swarm` remains the dev pair. |
| [`packages/scelo-py/`](packages/scelo-py/) | **scelo for Python** (`pip install scelo`, `import scelo as sc`). The brain layer as a library: the IDE's typing, cleaning, life tables, reserving engine, curves, risk, pricing, fairness, the WMTR forecast (bit-exact with the IDE) and a client for the bundled swarm. numpy + pandas only. |
| [`packages/scelo-r/`](packages/scelo-r/) | **scelo for R** (`library(scelo)`, `sc_clean(df)`, `sc_reserve(df)`). The same functions with `sc_` names, base R only, tested against the Python package's numbers. |
| [`apps/web/`](apps/web/) | The React + Vite renderer. Workspace shell (Monaco editor + file tree + xterm terminal + sidebar panels: files, search, outline, git, problems, tests), the Scelo brain layer (soft → tools → hard workstations), the workspace AI panel, the welcome view, the swarm route. |
| [`LICENSE`](LICENSE) | Scelo IDE Source-Available License v1.1. See [License](#license). |
| [`CONTRIBUTING.md`](CONTRIBUTING.md) | How to file bugs, propose changes, set up locally, the commit / PR conventions. |
| [`SECURITY.md`](SECURITY.md) | Responsible-disclosure policy. |
| [`ONBOARDING.md`](ONBOARDING.md) | Architecture tour — the apps/web ↔ apps/scelo-ide IPC contract, the bus pattern, migrations, sample workspaces, house rules. |
| [`logo/`](logo/) | The Scelo mark as a standalone SVG and a React component. |

## Scelo without the IDE: Python and R

For actuaries who would rather write code than click, the brain layer ships
as two libraries with the same functions, the same defaults and the same
numbers as the workstation:

```python
import scelo as sc
df  = sc.load("claims.csv")      # typed the way the IDE types it
df  = sc.clean(df)               # the cleaning banner's safe ops, audited
res = sc.reserve(df)             # chain ladder, Mack, BF, ODP bootstrap
sc.report(res, to="pack.html")   # a board pack: tables that carry their basis and hash
```

```r
library(scelo)
df  <- sc_load("claims.csv")
df  <- sc_clean(df)
res <- sc_reserve(df)
sc_report(res, to = "pack.html")
```

See [`packages/scelo-py/README.md`](packages/scelo-py/README.md) and
[`packages/scelo-r/README.md`](packages/scelo-r/README.md); `sc.cheatsheet()`
/ `sc_cheatsheet()` print the one-screen map.

## Quick start

Prerequisites: [Bun](https://bun.sh) ≥ 1.1.

```bash
git clone git@github.com:intelligentactuaries/scelo.git
cd scelo
bun install

# Renderer dev server (browser preview at localhost:5173)
bun run dev:web

# Full Electron IDE — builds main + launches Electron
bun run dev
```

To produce a signed installer for your platform see the
[CONTRIBUTING.md](CONTRIBUTING.md) build section.

## Reporting bugs, concerns, issues

Three channels, all read by the maintainers:

- 🐛 **[GitHub Issues](https://github.com/intelligentactuaries/scelo/issues)** — the public default once the repo flips to open.
- 📬 **bugs@scelo.ai** — for reports you'd rather keep off the public tracker.
- 📬 **scelo@scelo.ai** + **scelo@intelligentactuaries.com** — general concerns, ethical worries, anything that isn't a clean bug.

For **security vulnerabilities**, please use the disclosure flow in
[`SECURITY.md`](SECURITY.md) (not the public tracker).

## Status

> *Active development. Pre-1.0. No public binaries yet.*

The Scelo IDE is in the polish phase of its v1 cycle. The core is
complete:

- Bundled Python 3.13 + R 4.3 + Pyright + R-LSP + ripgrep + git
- Monaco editor with file tree, terminal, search, source control,
  problems panel, tests panel
- Workspace-scoped AI panel (Ollama default; BYO Claude / OpenAI /
  Gemini / OpenAI-compat key in the OS keychain)
- Soft → tools → hard pipeline as the canonical model view, with
  three scoped chatbots and a Hard Data workstation that ties out
  to the swarm (`apps/swarm`: 192-agent council + 1000-agent society)
- Sample workspace scaffolds (`life-pricing`, `climate-risk`,
  `scelo-brain`, `reserving`) you can spin up in one click
- Data-aware viewers for CSV, Markdown, and Jupyter notebooks
- Per-workspace session persistence: nothing clears unless you ask

What remains before v1:

- [ ] Real signing certificates (Apple Developer + Windows EV) — paid
      prerequisites. Until they're in place, installer artefacts ship
      unsigned and Gatekeeper / SmartScreen warn on first launch.
- [ ] First public release notes + signed installer artefacts on the
      *Releases* tab.
- [x] Flip this repository from private to public. (done 2026-05-26)

## Concepts

### The pipeline

<div align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="logo/pipeline-dark.svg" />
    <img src="logo/pipeline-light.svg" alt="soft data → brain layer (tools) → hard data, one-way" width="640" />
  </picture>
</div>

One-way edges only. Soft never writes to hard directly; hard never
reads from soft. The tools layer is where the audit trail lives.

### Nanoeconomics carve-out

Anyone using Scelo for **nanoeconomics-for-poverty-eradication** work,
based on the published Nanoeconomics Methodology, can use it free of
charge with no revenue cap. Conditions and the annual-report
mechanics are in [LICENSE](LICENSE) §3. Submissions go to both:

```
scelo@intelligentactuaries.com
nanoeconomics@scelo.ai
```

## License

[Scelo IDE Source-Available License v1.1](LICENSE).

The pricing is published, not negotiated. In short:

| Who you are | What you owe |
|---|---|
| Anyone using Scelo itself (install, modify, fork, distribute) | Nothing. Free for any purpose, including commercial. |
| For each **Licensed Product** you build using Scelo, on its first **ZAR 1,000,000** of lifetime Gross Revenue | Nothing. The first ZAR 1M per product is royalty-free. |
| For each Licensed Product, on Gross Revenue above ZAR 1,000,000 lifetime | A flat **3%** royalty on the excess, annually in arrears, for the lifetime of that product. A [Commercial License](mailto:legal@intelligentactuaries.com) is available as an optional alternative for parties wanting fixed fees or expanded rights. |
| Anyone applying the published Nanoeconomics Methodology to **poverty-eradication work** | Free regardless of revenue, conditional on a public annual report submitted to both `scelo@intelligentactuaries.com` and `nanoeconomics@scelo.ai`. |
| Anyone who misrepresents revenue, product boundaries, or carve-out eligibility | Auto-termination of the offending Product(s); back-charge = unpaid 3% royalty + SARB prime+3% compound interest, retroactive to first non-conforming use, plus legal costs. |

"Licensed Product" is defined broadly in §1.6 of the License: any
product, service, application, model, dataset, library, simulation,
report, or other distributable or revenue-generating artefact that
used Scelo in a non-trivial way to build. Per-product fragmentation
to dodge the threshold is prohibited (§7(g)).

The license is global. The Licensor is incorporated in the Republic
of South Africa, contract is governed by South African law, but
disputes default to ICC arbitration and the Licensor can enforce IP
rights in any competent court worldwide. Read the full text: it
covers attribution, the royalty-reporting mechanic, prohibited acts,
the abuse remedy, warranty disclaimer, liability cap, and consumer-
protection carve-outs.

⚠️ **Not legal advice.** Before relying on this license, consult
counsel in your jurisdiction.

## Contact

| Topic | Where |
|---|---|
| Bugs | **bugs@scelo.ai** · [GitHub Issues](https://github.com/intelligentactuaries/scelo/issues) |
| Security vulnerabilities | **security@intelligentactuaries.com** · see [`SECURITY.md`](SECURITY.md) |
| General Scelo | **scelo@intelligentactuaries.com** · **scelo@scelo.ai** |
| Commercial licensing | **legal@intelligentactuaries.com** |
| Nanoeconomics Annual Report | **scelo@intelligentactuaries.com** **and** **nanoeconomics@scelo.ai** |
| Lab | **hello@intelligentactuaries.com** · [intelligentactuaries.com](https://intelligentactuaries.com) |

---

<sub>Scelo is a project of [Intelligent Actuaries (Pty) Ltd](https://intelligentactuaries.com),
an AI research lab for actuarial science.</sub>
