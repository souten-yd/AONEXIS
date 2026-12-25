<div align="center">

<h1><picture><source media="(prefers-color-scheme: dark)" srcset="docs/readme/logo-dark.svg"><img src="docs/readme/logo-light.svg" alt="AONEXIS" width="440"></picture></h1>

**The computer at home, all of it, from the phone in your hand.**

English · [日本語](README.ja.md)

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/readme/hero-dark.webp">
  <img src="docs/readme/hero-light.webp" alt="An AI team at work on a star-map app, seen on a phone and on a wide screen: one question waiting for an answer, one finished job ready to merge" width="940">
</picture>

</div>

AONEXIS is a server you run on your own Linux PC or Apple silicon Mac. Open it in a browser and the machine is there: its terminals,
apps, files and local models, the books you own, and a team of AI agents that writes code while you sleep.

```bash
git clone https://github.com/souten-yd/AONEXIS.git
cd AONEXIS

# Linux (Ubuntu 24.04+)
./deck.sh

# Mac (Apple silicon)
deploy/macos/install.sh
```

Then open `http://127.0.0.1:8765`. It listens only on that machine until you decide otherwise.

<sub>The interface is in Japanese. Every screenshot here is the real interface filled with made-up data: the projects, books, telescopes and inventions do not exist.</sub>

## 11 p.m., lights off, one more idea

You are in bed. You type one sentence into your phone: *add a meteor shower calendar to the star map*. You put the phone down.

On the machine downstairs, a team leader reads the code, writes a plan and hands out the pieces. One agent builds the data, another the
screen, each in its own git worktree so they can't trip over each other. Claude Code, Codex and OpenCode can sit on the same team, and
OpenCode can run on a model on your own GPU.

Nobody gets to say "done" and be believed. AONEXIS runs the check commands itself, and work that fails goes back to whoever wrote it. If the
leader needs a decision, the question waits on your screen with buttons to press. If one agent hits its usage limit, another can pick up the plan.

In the morning there is a finished job with its test results and changed files. Your branch hasn't moved. It moves when you press **取り込む** (merge).

<sub>You bring your own accounts for the cloud agents. Teams have done real work on Linux; on a Mac, only stand-in agents have been tested so far.</sub>

## The train goes into a tunnel

You started a long build from the platform. At 9 of 88, the signal dies.

<p align="center"><img src="docs/readme/terminal.webp" alt="A terminal on a phone: the connection drops at 9 of 88, and when it returns the job is at 50 of 88" width="270"></p>

When it comes back, so does your terminal, with the job at 50 of 88. It never stopped, because it was never running in your browser. It lives in
tmux on the machine at home, and it will still be there after you close the tab, switch from phone to laptop, or restart AONEXIS itself.

We cut the connection for real to record this. Only the job is a demo script.

The keys a phone lacks (Esc, Tab, Ctrl, arrows) sit in a row under the screen.

Chat works the same way. The answer is written on the server, so you can ask something slow, lock the phone, and read it later.

## Ask the book you bought

<img src="docs/readme/book.webp" alt="Left: an answer from a local model with three citations and a lock on the conversation. Right: the quoted passage behind citation D1" width="620">

Drop in a PDF or EPUB you paid for and ask it a question. A model on your own machine reads it and answers with numbered citations. Tap one and
you get the passage it came from.

The moment a protected book is read, the conversation locks itself: 🔒 local models only, from then on. Cloud models can't open the book. If
a passage from it turns up in a request bound for the cloud anyway, the gateway recognises the text and refuses to send it.

It also knows when to keep its hands off. ISO, IEC, JIS, ASTM and IEEE sell their standards under terms that forbid feeding them to an AI, so
AONEXIS won't, not even to a local one. You can still read them yourself.

A book in the wrong language can be translated cover to cover, overnight, by the same local model. The original stays.

## Give it the mornings. Keep the last word.

<img src="docs/readme/workflow.webp" alt="A workflow: every morning at 7, search papers, summarise the new ones with a local model, wait for a person to approve, then send and save" width="900">

Every day at seven: search for new papers, have a local model boil each down to three lines, and stop. The step with the raised hand is
you. Nothing goes out until you approve it.

You draw this by connecting boxes, and there are 61 kinds: schedules, web pages, databases, SSH, Git, OCR, models, and more. A dry run walks
the whole thing without touching anything. Workflows that can travel can be exported as a single file that runs without AONEXIS.

## A table that admits what it doesn't know

<img src="docs/readme/research.webp" alt="A research result comparing three telescopes. One weight is tapped, showing the quoted sentence and its source; cells without evidence say unknown" width="900">

Ask for a comparison and Deep Research goes and reads. Every value must come with a sentence from the source, and code checks that the
sentence is really there. Tap a value to see it. When it isn't there, the cell says **不明** (unknown) instead of something plausible.

You choose how far it goes: **quick** answers in the chat, **standard** writes a report in a few minutes, **thorough** takes up to ten and reads the
papers and official documents too.

In written reports, numbers that turn out to have no support are taken out and listed at the end, so you can see what was dropped.

## And the rest of the drawer

<img src="docs/readme/pocket.webp" alt="Three phone screens: the machine's health, a news channel, and patent cases with their deadlines" width="860">

**Home** tells you in one glance whether the machine is fine: GPU, temperature, which model is answering and how fast. **News** is a channel you
program with your own topics, with a digest every morning. **Patent** keeps your inventions, their claims and the deadlines coming at you, and only
local models may help with them.

Your scripts and services become **Apps** you can start and stop from the sofa. The desktop itself opens in a tab, and your phone becomes its trackpad
(Linux). Behind all of it is one OpenAI-compatible address, `/api/v1/llm/v1`, so your own programs can use the same local models: they start when
asked, and line up when memory runs short.

[Everything it does, with the fine print →](docs/features-overview.md)

## Linux or Mac?

Both run the same screens. Linux came first and still does more.

| | Linux | Mac |
|---|---|---|
| Local models | llama.cpp on Vulkan or ROCm, plus engines for very large models on AMD GPUs | llama.cpp and Strata on Metal. MLX is wired in but not yet tried with a real model |
| Keeps running through | systemd | launchd, with an optional menu bar app |
| Remote desktop in the browser | Yes | Not yet |
| Fan control and GPU tuning | Yes, on supported hardware | No, macOS handles it |
| Agents' sandbox | podman | Apple's `sandbox-exec`, with thinner walls |

Mac support starts with release ControlDeck_v0.453. The commands above give you the newer `main`.
[Every difference, route by route →](docs/ROUTE-MAP-MACOS.md)

## Setting it up

**Linux.** `./deck.sh` installs what's missing, builds the interface, asks you to create an administrator and starts. `./deck.sh service` keeps it
running after a reboot. You need Ubuntu 24.04 or newer.

**Mac.** `install.sh` needs no administrator rights and no Homebrew. Everything goes into `~/ControlDeck`, and it starts when you log in. It ends by
printing the command that creates your administrator. Add `brew install tmux` if you want terminals that outlive a restart.

**Your phone.** Set `server.host` in the config, then connect over Tailscale or WireGuard. Add the page to your Home Screen and it opens like an app.
Notifications and passkeys need HTTPS.

**Updates** come from the settings screen, by hand or while the machine is idle. AONEXIS backs up first and goes back to the old version if the new
one doesn't start.

[Commands, configuration, PostgreSQL and optional tools →](docs/setup-and-operations.md) · [CPU fan reads N/A? →](docs/motherboard-sensors.md)

## Before you trust it with your machine

Whoever gets into AONEXIS gets your computer. So it never runs as root, stays on `127.0.0.1` until you change that, supports passkeys and two-factor
login, encrypts stored secrets, limits file access to folders you name, and writes important actions to an audit log. Please don't put it on the open internet.
[Security model →](docs/security-model.md)

Some things are built but not yet proven, and you should know which:

- Renting a GPU from **RunPod** has only ever been tested against a mock.
- Sending model requests to a **second computer** at home hasn't been tried on real hardware.
- **Push notifications** follow Apple's documentation, but arrival on a real iPhone hasn't been confirmed.

The [implementation log](docs/implementation-status.md) records what was tested, how, and what broke. It is long, blunt, and in Japanese.

## Look inside

FastAPI and React, with a [map of every feature](docs/FEATURE-MAP.md) and [every route data can take](docs/ROUTE-MAP.md), both generated from the code.
Start with the [architecture](docs/architecture.md), the [requirements](docs/requirements.md) or the [roadmap](docs/ROADMAP.md).
To add your own screen, see the [Plugin SDK](docs/plugin-sdk.md). The docs are mostly in Japanese.

<div align="center">
<br>
<img src="docs/readme/star.svg" alt="" width="56">

<sub>This star turns while the AI is thinking.<br>AONEXIS was once called Ubuntu Control Deck. <a href="LICENSE">Apache License 2.0</a>, © 2026 souten-yd.</sub>
</div>
