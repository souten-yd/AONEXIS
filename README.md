<div align="center">

# 🎛️ AONEXIS

**Run your Linux box or Mac, your local LLMs, and your research desk from one browser tab — including the one in your pocket.**

<sub>Formerly <i>Ubuntu Control Deck</i>.</sub>

![Ubuntu 24.04+](https://img.shields.io/badge/Ubuntu-24.04%2B-E95420?logo=ubuntu&logoColor=white)
![macOS (Apple silicon)](https://img.shields.io/badge/macOS-Apple%20silicon-000000?logo=apple&logoColor=white)
![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-3776AB?logo=python&logoColor=white)
![FastAPI](https://img.shields.io/badge/backend-FastAPI-009688?logo=fastapi&logoColor=white)
![React](https://img.shields.io/badge/frontend-React%20%2B%20TypeScript-61DAFB?logo=react&logoColor=black)
[![License: Apache-2.0](https://img.shields.io/badge/license-Apache--2.0-blue)](LICENSE)
![local-first](https://img.shields.io/badge/local--first-yes-blueviolet)
![no Docker required](https://img.shields.io/badge/Docker-not%20required-lightgrey)

<img src="docs/readme/nexarch-team.png" alt="Nexarch: a team leader splitting work across AI agents, with a kanban of tasks" width="860">

<sub>Screenshots are from the test suite with made-up data. The UI itself is in Japanese.</sub>

</div>

## ✨ In 30 seconds

AONEXIS is a self-hosted web app for a Linux (Ubuntu) machine or an Apple silicon Mac. It started as "see CPU and restart a service from my phone"
and grew into a **local-first AI workbench**: it launches apps, keeps terminals alive, runs workflows, manages local LLM
runtimes behind one gateway, and turns your books, papers, standards and patents into a searchable, citable knowledge base —
without sending the protected ones anywhere.

- 📱 **Phone-first UI** — a PWA with a drawer menu, touch trackpad, and an iPhone-friendly terminal.
- 🏠 **Local-first** — no accounts, no cloud needed. Cloud and external GPUs are opt-in and fenced.
- 🧩 **One screen per job** — monitoring, apps, terminals, workflows, models, knowledge, patents, news, AI coding agents.

```bash
git clone https://github.com/souten-yd/AONEXIS.git && cd AONEXIS
./deck.sh
```

`deck.sh` installs what's missing, builds the frontend, creates your admin user, and starts the server at
`http://127.0.0.1:8765`. Run it again after pulling new code and it reloads the running service.

**On a Mac (Apple silicon):** run `deploy/macos/install.sh` instead. It needs no administrator rights or Homebrew, keeps everything in
`~/ControlDeck`, and starts at login through launchd; `--uninstall` removes the launchd entries and keeps your data.
Install from a `git clone` (as above) and you can update from the browser: *Settings › 更新とバックアップ*, by hand or automatically when idle.
It backs up first and returns to the previous version if the new one doesn't come up. This needs the Command Line Tools for `git`
(`xcode-select --install`). Pulling new code and running `install.sh` again also works.
If Xcode or the Command Line Tools are present, it also builds `~/ControlDeck/AONEXIS.app`: its own window plus a menu bar item to start, stop and
restart the services. Quitting the app doesn't stop the server.
Features that depend on Linux (systemd, AMD GPU tuning, fan control, `apt` packages) aren't available on macOS.

## 🗺️ The big picture

```mermaid
flowchart LR
    Phone["📱 Phone / laptop browser"] -->|"Tailscale / WireGuard"| CD["🎛️ AONEXIS<br/>FastAPI + React"]
    CD --> Sys["🖥️ Your Linux box or Mac<br/>apps · terminals · files · desktop"]
    CD --> GW["🚪 LLM gateway<br/>/api/v1/llm/v1"]
    GW --> L["🧠 Local runtimes<br/>llama.cpp · Strata · Maya · Radiance"]
    GW -. "public jobs only" .-> RP["☁️ RunPod<br/>daily spend cap"]
    CD --> K["📚 Knowledge<br/>books · standards · patents · papers"]
    CD <-->|"peer link"| N["📰 Noesis"]
    CD --> AD["🎨 Add-ons<br/>MediaForge · SonicForge"]
```

## 🎢 What you get

### The machine room

| | |
|---|---|
| 📊 **Watch everything** | CPU, RAM, GPU, VRAM, temperature, disk, network — live over WebSocket, AMD GPUs via `amd-smi`. Thresholds ping Discord, Slack, or any webhook. |
| 📦 **Apps that outlive your session** | Python/shell scripts, binaries, systemd services, or URLs. Start, stop, tail logs, health-check — all as systemd user units, so closing the browser (or SSH) kills nothing. |
| ⌨️ **A terminal that never forgets** | tmux-backed sessions survive reloads, network drops, and backend restarts. On iPhone: helper key bar, copy/paste sheets, and a scroll-history rail. |
| 🖥️ **Desktop in a tab** | Headless RDP through guacd + xrdp. On touch devices it becomes a trackpad: tap to click, hold to drag, two fingers for right-click and scroll. |
| 🗂️ **Files** | Browse and edit inside the roots you allow — and nowhere else. |

<img src="docs/readme/machine-room.png" alt="Settings: server mode frees RAM by stopping the desktop, with live RAM and VRAM numbers" width="860">

### Automation you can trust

🔀 A React Flow canvas with **61 node types** — app control, branching, loops, HTTP, scraping, browser automation, LLM, RAG,
Deep Research, OCR, databases, SSH, Git, human approval, and more. Pre-flight checks run before anything executes; draft runs
stay separate from your published version; single nodes can be replayed; every node has timing and token traces; and regression
tests re-run after each change. App Studio exports a workflow to a `.pyz` or standalone binary (the target only needs `python3`),
and Project Lab runs only the build/test profiles you declared yourself.

### Local LLMs, properly managed

🤖 Everything — chat, workflows, coding agents, Add-ons — talks to **one gateway** (`/api/v1/llm/v1`). It resolves the model,
starts it on demand, and queues requests when the KV pool is full, so three tabs generating at once don't take each other down.

| Runtime | Notes |
|---|---|
| llama.cpp / any OpenAI-compatible endpoint | One systemd unit per GGUF with its own context, KV cache, GPU offload, sampling |
| Strata | Opt-in engine for large mixture-of-experts GGUFs on a single GPU, installed in user space |
| Maya | Opt-in add-on for very large models (a ~96 GB GGUF); weights are never downloaded at install |
| Radiance / Sly-Radiance | Opt-in, run as rootless podman containers on AMD GPUs; weights are yours to supply |

☁️ **RunPod, hands-off (opt-in).** Paste an API key once and AONEXIS can pick the cheapest GPU that fits, start a Pod or
Serverless endpoint for a job, and tear it down afterwards. A **daily spend limit**, a Pod cap, and a "stop everything" button
are enforced server-side. It is used only for public-weight inference on jobs whose data class allows it.

<img src="docs/readme/runpod.png" alt="External GPU (RunPod): today's spend against the daily cap, what the autopilot did and why, and an emergency stop" width="860">

### Knowledge, patents, and research

📚 **Knowledge** is one unified store for text, web pages, papers, **books, standards, and patents**.

```mermaid
flowchart LR
    U["⬆️ Upload from your device<br/>or register a file"] --> I["🚪 Single intake"]
    I --> S{"📋 Policy sheet<br/>what may AI do with this?"}
    S --> R["📖 PDF reading ladder<br/>text → tables → vision re-read"]
    R --> X["🔎 Index<br/>keyword · semantic · reranker"]
    X --> Q["💬 Search · chat · Deep Research<br/>with citations"]
    R --> T["🈯 Full-text translation queue<br/>original kept, pausable"]
    S -. "protected: local only" .-> R
```

- **Every source passes one policy sheet.** It decides, per document, whether it is protected, whether AI may read it, whether a
  *local* model or VLM may, whether anything may go to the cloud, and whether it may sync to Noesis. Later stages only read the verdict.
- **Careful PDF reading.** Reading starts cheap and escalates by stage; unreadable tables can be re-read by a vision model
  (only for documents whose policy allows it).
- **Translate whole books and standards** in a server-side queue — original text kept, pause/resume/stop/re-translate,
  and it steps aside while you are chatting with a local model.
- **Upload from the device you are holding** — the file picker sends files straight to the server.

📑 **Patents** — case workspaces with searchable claims and full-text search over your patent literature.
🔬 **Deep Research** plans, asks sub-questions, searches in rounds, re-checks coverage, and writes a cited report from the web,
PDFs, academic databases, GitHub, your own collections, and more. Claims are checked against their evidence, and **numbers with
no supporting source are dropped** rather than shipped.

### Agents that write the code

| | |
|---|---|
| 🧭 **AI Commander** | Claude, Codex, OpenCode and Gemini CLIs on one screen — as many consoles as you like, separate accounts, usage-limit detection with automatic resume. Consoles are plain tmux sessions. |
| 🤝 **Nexarch (AI team)** | A team of agents with assigned roles. The code, not the agent, decides pass/fail by running the checks itself. |
| 💻 **OpenCode v2** | Optional coding agent wired to the gateway, also available as a `code.agent` workflow node. |
| 📦 **Dev sandboxes** | `./deck.sh sandbox` gives agents a lightweight box to work in, with no credentials passed in. Everything they produce is reviewed before merge. |

### Add-ons and friends

🎨 **MediaForge** (image/3D) and 🎵 **SonicForge** (music/sound) are separate repositories, installed as Add-ons that use the same
gateway and GPU arbitration. 📰 **News** collects and reads feeds. 🔗 **Noesis** is a companion news/knowledge hub; AONEXIS can
search it alongside your local knowledge and keep a peer link with it — protected documents are never asked of it.

### Keeping it healthy

🔄 **Self-update** from signed GitHub Releases. 🚦 **Gate** — `./deck.sh dev-check` runs the checks a change has to pass before
it counts as done. 🩺 **Diagnostics** screen. 🧭 **Route map / Feature map** — generated maps of what talks to what
([ROUTE-MAP](docs/ROUTE-MAP.md), [FEATURE-MAP](docs/FEATURE-MAP.md)).

## 🔒 Privacy & safety

- **Local first.** Models run on your machine; nothing leaves unless a route is explicitly allowed and checked.
- **Protected material stays home.** Purchased books, licensed standards, and unpublished patents are never sent to cloud LLMs;
  the policy sheet decides per document and every later stage obeys it.
- **RunPod is for fenced jobs only** — public-weight inference on data classes that allow it, home-initiated, with a daily cap.
- **Never runs as root.** Privileged actions go through a narrow helper. No `shell=True`; paths are resolved and checked against allowed roots.
- **Locked down by default.** Role-based access, TOTP two-factor, CSRF and origin checks, secrets encrypted at rest and kept out of logs.
- **Audited.** Destructive and important actions are written to an audit log; AI-written code is reviewed before it is merged.

Details: [security model](docs/security-model.md), [standards license policy](docs/standards-license-policy.md).
Do not expose AONEXIS to the open internet — use Tailscale or WireGuard.

## 📋 Requirements

- **Linux:** Ubuntu 24.04+ (needs a systemd user session — 22.04 ships Python and Node too old)
  - Python 3.11+ and Node.js 18+ — `deck.sh` offers to apt-install them if they're missing
- **Mac:** Apple silicon, macOS 14+ — `deploy/macos/install.sh` sets everything up inside one folder (no admin rights, no Homebrew)

## Everyday commands

```bash
./deck.sh service            # register as a systemd user service (starts on boot)
./deck.sh status             # is it running?
./deck.sh stop               # stop it
./deck.sh admin <name>       # add an administrator
./deck.sh passwd <name>      # change a password
./deck.sh reset-totp <name>  # recover from a 2FA lockout
./deck.sh backup             # back up DB, config, and units
./deck.sh restore <file>     # restore from a backup
./deck.sh enable-desktop     # turn on headless remote desktop for this machine
./deck.sh searxng            # install SearXNG for Deep Research
./deck.sh test               # run the backend test suite
```

Run `./deck.sh` again after changing code and it reloads the running service.

## Configuration

Everything lives in `config/config.yaml` (see `config/config.example.yaml`).

| Key | What it does |
|---|---|
| `server.host` / `server.port` | Where to listen. Defaults to `127.0.0.1:8765` |
| `files.allowed_roots` | The only paths file operations can touch |
| `data_dir` | Where the database, logs, and models live |
| `codedev_dir` | Project folder for OpenCode and Project Lab. Defaults to `CodeDEV` next to `data_dir` |
| `git_apps_dir` | Where GitHub-managed repositories are cloned |

**Reaching it from your phone:** change `server.host`, then connect over Tailscale or WireGuard.
Don't expose this to the open internet.

**Postgres instead of SQLite:** `./deck.sh database postgresql`. It verifies the connection first, backs up your
current SQLite database, and stores credentials in `config/database.env` (mode 0600) — never in a unit file, YAML, or log.

## Optional: coding agents

OpenCode is off until you ask for it. When you do, it wires itself up — gateway endpoint, API key, and all.

```bash
./deck.sh feature install opencode
./deck.sh feature enable opencode
```

It shows up as its own screen and as a `code.agent` workflow node. The default model is `auto`, meaning requests
go to whichever model is already loaded instead of spinning up a second one. `implement` and `fix` rewrite files,
so commit first. Turn it off with `feature disable`, remove it with `feature uninstall`.

You can also register standalone web apps as GUI plugins — see the [Plugin SDK](docs/plugin-sdk.md).

## Optional: motherboard fan and temperature sensors

The CPU fan, the case fans and the board's temperature sensors live on a Super-I/O chip, and Linux does not read
them unless a driver for that chip is loaded. Without one the dashboard shows the PSU and GPU fans only, and the
CPU fan reads N/A — the figure is genuinely unavailable rather than zero.

Find out which chip you have, then load its driver:

```bash
sudo sensors-detect --auto      # identifies the chip and names the module
sudo modprobe nct6775           # Nuvoton NCT67xx — most AMD/Intel desktop boards
sensors                         # a new nct67xx section means it worked
```

Make it survive a reboot with `echo nct6775 | sudo tee /etc/modules-load.d/nct6775.conf`.

**If `sensors` shows nothing new,** the module loaded but did not attach: ACPI has claimed the chip's I/O ports and
the driver steps aside rather than fight it. `lsmod` will show the module with a use count of 0 and no new entry
appears under `/sys/class/hwmon`. Getting past that needs a kernel parameter and a reboot:

```bash
# add acpi_enforce_resources=lax to GRUB_CMDLINE_LINUX_DEFAULT
sudo nano /etc/default/grub && sudo update-grub && sudo reboot
```

That tells the kernel to let the driver touch registers ACPI also claims. It is the standard remedy and normally
harmless, but the two really can contend for the same chip, so it is your call rather than something AONEXIS
does for you. Observed on an ASRock X870 Taichi Creator: the module loads, does not attach, and needs this.

**Naming.** AONEXIS reports a fan as the CPU fan only when something names it one — `fanN_label` from the
driver, or a label from `/etc/sensors.d` that `sensors -j` picks up. It will not take a fan by number: `fan1` being
the CPU fan is a convention, and following it reports a case fan or a pump as the CPU's.

## 🛣️ Roadmap (planned, not shipped)

Tracked in [docs/ROADMAP.md](docs/ROADMAP.md). Planned: a distributed bulletin board and a shared registry of lessons and skills
over Noesis, and a knowledge-map / idea-canvas layer on top of Knowledge. None of this is available yet.

## Layout

| Directory | Contents |
|---|---|
| `backend/` | FastAPI backend (auth, apps, monitoring, files, terminals, workflows, remote, GitHub, LLM) |
| `frontend/` | React + TypeScript + Vite frontend (PWA) |
| `scripts/` | Helper scripts (compatibility wrappers for `deck.sh`) |
| `deploy/` | systemd units and reverse proxy examples |
| `docs/` | Requirements, design notes, and implementation status |

## Docs

Written in Japanese. [Implementation status](docs/implementation-status.md) is the most current record of what works.

- [Requirements](docs/requirements.md) · [Architecture](docs/architecture.md) · [Implementation plan](docs/implementation-plan.md)
- [Security model](docs/security-model.md) · [UI/UX guidelines](docs/ui-ux-guidelines.md) · [Mobile layout](docs/mobile-layout.md)
- [Route map](docs/ROUTE-MAP.md) · [Feature map](docs/FEATURE-MAP.md) · [Roadmap](docs/ROADMAP.md) (the maps are generated; most docs are in Japanese)
- Workflows: [node catalog](docs/design-workflow-node-catalog.md) · [dry-run & metadata](docs/design-workflow-dry-run-metadata.md) · [integrated IDE](docs/design-workflow-integrated-ide.md)
- [Published apps & Project Lab](docs/design-workflow-runner-project-lab.md) · [App Studio](docs/design-application-builder.md) · [OpenCode feature](docs/design-opencode-feature.md)

## License

[Apache License 2.0](LICENSE) — Copyright 2026 souten-yd.
