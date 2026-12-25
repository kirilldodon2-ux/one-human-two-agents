<img src="media/cover.png" alt="1+2: one human, two agents. A studio that runs on plain files." width="100%">

# One human, two agents

This is how my studio works. I bring ideas and say yes or no. Codex and Claude do the work and check each other. Everything they need to remember is in plain files, in Git, on one Mac.

It is not a framework. It is what was left after eleven weeks of throwing things out.

| 10 October to 25 December 2026 | |
|---|---|
| Rows in the journal | **766** |
| Written by Codex, Claude and me | **523**, **170** and **73** |
| Commits in the journal's Git | **991** |
| Servers | **0** |
| AI plans | **2**, $20 a month each |

## What it gives you

- **One memory for all your AI apps.** Rules, state and notes are files in one folder, so every agent reads the same ones.
- **A log of everything.** Who did what, when, and where the proof is. One journal for all projects.
- **Long memory.** A new chat starts from the files, where the old one stopped. Nothing depends on a chat history.
- **Agents that talk to each other.** They pass jobs in `HANDOFFS.md`. One leads, the other checks, then they swap.
- **Many projects, nothing lost.** Each has its own page and its own chat. I run nine.
- **Looking back.** Every day becomes one page. Once a week it asks what I had to say twice, and a yes turns that into a rule.
- **Work from anywhere.** The work lives on the computer, not in the chat. Pick it up from your phone with [Claude Code](https://code.claude.com/docs/en/remote-control) or [Codex](https://learn.chatgpt.com/docs/remote-connections) and it goes on in the same files.
- **Human first.** You have the last word. Nothing is published, sent, paid or deleted without your yes.
- **Two $20 plans are enough.** I run all of this on Claude Pro and ChatGPT Plus. When one hits its limit, the other goes on from the same files. For the quality, look at what came out: [dodon.one](https://dodon.one/), [Roast My Business](https://github.com/kirilldodon2-ux/roast-my-business), [Unwrap My Year](https://github.com/kirilldodon2-ux/unwrap-my-year), [Fly My Doodle](https://github.com/kirilldodon2-ux/fly-my-doodle).
- **Nothing else to rent.** No server and no database. Text files and Git.

**Works with** Claude Code and Codex, every day, here. Cursor, Google Antigravity, GitHub Copilot, Gemini CLI, Windsurf, OpenCode and Zed read the same `AGENTS.md`, so they can join. I have not run the system with them yet.

**Whose taste is in it?** Yours. My plans, clients and taste stay at home. The books come empty, and five of my notes are there to show what a note looks like.

## The map

<picture>
  <source media="(prefers-reduced-motion: reduce)" srcset="media/map-still.svg">
  <img src="media/map.svg" alt="One line through the studio. I say a thing once. Codex and Claude lead and check in turns, in nine project rooms. I look at it: no sends it back and they swap, yes ships it. One door writes one row at a time into a journal of 766 rows. On Monday they look for what I said twice, and my yes makes it a rule." width="100%">
</picture>

The red dot is one job. It gets a no first, goes round again and comes back with a yes. The numbers and the strip are the real journal. The two red marks on the strip are only an example.

## See it move

```sh
python3 play.py
```

It builds an invented studio in a temporary folder and gives it a bad day. Twelve programs write in the same second. An agent gets cut off and sends everything again. Somebody edits the journal by hand. Claude ships something and forgets to say so. It needs Python 3.10, Git and nothing else.

```text
1. Everybody writes at the same second
   12 rows, 12 different numbers, A001 to A012. Nothing lost, nothing written twice.
2. An agent is cut off, forgets, and sends the same thing again
   "I have this one already." It hands back the same number, and there are still 12 rows.
3. Somebody edits the journal by hand
   Refused: Uncommitted shared-core edit: ACTIVITY.csv; resolve it before sync
```

`python3 play.py --keep studio` leaves the folder there so you can look around.

## One job, from the first word to the journal

1. **I say it once, in my own words.** If taste is involved, my words travel with the job exactly as I said them.
2. **One agent leads.** It reads the project's `PROJECT.md`, not the old chat.
3. **The other one checks**, on a copy. It reports, it does not repair.
4. **I look at it.** Pictures, sound and movement get a preview first. Nothing leaves the Mac without my yes.
5. **It goes into the journal** with the proof next to it, and the "Now" block in `PROJECT.md` changes in the same turn.
6. **What I had to say twice** comes back on Monday as a possible rule. Three at most. I say yes or no.

## What is in here

| | |
|---|---|
| [`scripts/core_sync.py`](scripts/core_sync.py) | The only door into the journal. Locks it, gives out the numbers, commits, survives being killed halfway |
| [`scripts/core_read.py`](scripts/core_read.py) | Finds the few rows a new chat needs, so it does not read all of them |
| [`scripts/daily_digest.py`](scripts/daily_digest.py) | Every commit of every project and every journal row of a day, on one page |
| [`scripts/log_reminder_hook.py`](scripts/log_reminder_hook.py) | Taps Claude on the shoulder when it shipped something and did not write it down |
| [`scripts/retro_feedback.py`](scripts/retro_feedback.py) | Collects what I praised and what I hated this week |
| [`starter/`](starter) | Empty books, the rules, a project page, a handoff page, a first entry and the list of forbidden commands |
| [`memory/`](memory) | How the agents remember my taste, with five real notes |
| [`WHAT-BROKE.md`](WHAT-BROKE.md) | The useful part |

The scripts are the ones I use. I took out private names and one retired helper, and translated the messages.

## Start your own hall

```sh
mkdir -p ~/studio && cp -R starter ~/studio/hall && cp -R scripts ~/studio/hall/
cd ~/studio/hall && git init && git add -A && git commit -m "The hall opens"
```

Put your projects next to it, in `~/studio`. The first project and its first idea go in like this:

```sh
mkdir projects/kite && cp projects/_template/PROJECT.md projects/kite/
python3 scripts/core_sync.py apply first-packet.json
```

From there on your agents do it. Tell them: *Read AGENTS.md and write down what we did today.*

For the reminder and the forbidden commands, copy what you need from `starter/claude-settings.json` into your own Claude Code settings.

## The journal is also a diary

Every row has a date, a name and a proof. That is most of a post already. One evening in December, as a post:

> Three new skills are public. One was called Rip My Year until somebody read it as *rest in peace*. The demon got a name with seventy words, because why not.

A day makes a post. A project makes a case page. A week makes a film, and the mistakes make the best part of it. I pick what goes out. The journal only makes sure that nothing worth telling is forgotten.

## Checked

```sh
python3 -m unittest discover tests
```

54 tests: four projects writing at once, a kill in the middle, the same job sent twice, files changed behind its back, links that lead out of the folder. In December an audit also killed it 110 times. Every row was written exactly once.

It runs on my Mac. I have not tried it on Windows or Linux.

---

## Who made this

I am [Kirill Dodon](https://dodon.one/). I make websites, Mac apps and films with AI agents, and I built this because I kept losing track of them. The ideas and the last word are mine, most of the typing is Codex and Claude. Say hello: [hello@dodon.one](mailto:hello@dodon.one).

[MIT](LICENSE). Take it, change it, use it at work. The handwriting on the map is [Caveat](https://github.com/googlefonts/caveat).
