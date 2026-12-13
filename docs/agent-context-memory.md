# How AI Coding Agents Build Context Memory

Dec 2, 2026 · Online version: https://claude.ai/artifact/KybXA1gqZesLKf43gHi24A

## TL;DR

An LLM agent remembers nothing between calls. Its memory is just text that someone chooses to put back into the prompt. Every agent's "memory system" is a set of answers to four questions:

1. **What gets saved?** Rules you write, facts the agent learns, past chats, or summaries.
2. **Where is it stored?** Markdown files, a database, a vector index, or a knowledge graph.
3. **How does it get back into the prompt?** It is always loaded, pulled in by a search, or fetched when the agent asks for it with a tool.
4. **What gets dropped when the window fills?** Old turns get summarized (compaction), old tool output gets cleared, or work gets handed to a sub-agent with a fresh window.

The coding agents mostly agree on this. Claude Code, Codex, Gemini CLI, Cursor and Copilot all use **plain markdown files in the repo** (`CLAUDE.md`, `AGENTS.md`, `GEMINI.md`, rules files) plus **compaction** of long sessions. Research frameworks such as MemGPT/Letta, Mem0 and Zep go further with **self-editing memory, vector search and knowledge graphs**. Files are simple and easy to audit. Databases scale, but they are harder to see into and to trust.

## The building blocks

There are two kinds of memory: **working memory** (the context window, lost when the session ends) and **long-term memory** (anything saved outside the model and copied back in later).

```
 The model sees only the context window; memory is what gets copied into it

 +----------------------+                 +==========================+
 | LONG-TERM MEMORY     |                 || CONTEXT WINDOW          ||
 | (survives restarts)  |                 ||                         ||
 |                      |                 || System prompt + rules   ||          +----------------+
 | Instruction files    |  load / search  ||   always loaded         ||  reads   |  THE MODEL     |
 |  CLAUDE.md, AGENTS.md| --------------> || Recalled memories       || -------> |  sees only     |
 | Saved facts          |                 ||   pulled in by search   ||          |  this          |
 |  memory tool, Mem0   |                 || Conversation turns      ||          +----------------+
 | Searchable history   |                 ||   oldest get summarized ||                  |
 |  past chats, vectors |                 || Tool results            ||                  |
 +----------------------+                 +==========================+                  |
            ^                                                                           |
            |                the agent writes new memories back                         |
            +---------------------------------------------------------------------------+
```

Think of the context window as a desk and long-term memory as a filing cabinet. The model can only read what is on the desk. Every memory system decides what moves between the cabinet and the desk, and when.

Researchers split long-term memory into three types, borrowed from psychology:

| Memory type | What it holds | Coding-agent example |
| --- | --- | --- |
| Working (short-term) | The current conversation and tool output | This session's chat, the files just read |
| Semantic | Facts and preferences | "We use pnpm, not npm" |
| Episodic | What happened before | "Last week we fixed the auth bug by pinning jwt 9.0" |
| Procedural | How to do things | A skill or rules file: "to release, run `make tag` then..." |

One number shapes all the design choices: windows hold roughly **200K to 1M tokens**, and quality drops well before the window is full ("context rot"). So the goal is not to store everything. It is to put **the smallest set of high-signal tokens** on the desk.

## How Claude does it

Claude has the most layered setup of the tools covered here. Claude Code uses **CLAUDE.md files** you write, an **auto memory** folder Claude writes, and **compaction**, **sub-agents** and **skills** to keep the window lean. The API exposes the same parts for your own agents.

### Claude Code

**1. CLAUDE.md: rules you write.** At launch, Claude Code loads every `CLAUDE.md` from the filesystem root down to your current folder and joins them (it does not override them). `CLAUDE.md` files in subfolders load only once Claude touches a file there. If there is no `CLAUDE.md`, it reads `AGENTS.md` instead.

```
<managed policy>/CLAUDE.md   <- company-wide, loads first, cannot be excluded
~/.claude/CLAUDE.md          <- you, every project
repo/CLAUDE.md               <- team, committed to git
repo/CLAUDE.local.md         <- you, this repo only (gitignored)
repo/web/CLAUDE.md           <- loads only when Claude works in web/
```

Files can pull in other files with `@path/to/file` (up to 4 hops deep). Keep each file under about 200 lines. `/context` shows what actually loaded.

**2. Auto memory: notes Claude writes.** When Claude learns something, or you say "remember that...", it writes a small file under `~/.claude/projects/<project>/memory/` and adds one line to an index:

```
memory/
  MEMORY.md             <- index, first 200 lines loaded every session
  user-role.md          <- one fact per file, read only when relevant
  feedback-testing.md
```

This is **progressive disclosure**: the cheap index is always loaded, and the detail is fetched on demand. Turn it off with `autoMemoryEnabled: false` or manage it with `/memory`.

**3. Compaction: summarizing the session.** Near the limit, Claude Code summarizes the conversation and keeps going. After compaction it **re-reads from disk** the root CLAUDE.md, auto memory, the plan, and up to 5 recently edited files, so rules are never lost to the summary. You can steer it:

```
/compact keep the list of failing tests and the DB schema decisions
/clear        # new task, wipe the window
/context      # see what is using tokens
```

**4. Sub-agents: a fresh window per job.** A sub-agent gets its own clean window plus CLAUDE.md, does the messy work (for example, read 40 files), and returns only its final report. The main window never sees the 40 files.

**5. Skills: procedures loaded on demand.** Only each skill's name and one-line description are always in context. The full `SKILL.md` loads when it is used, and its scripts run without being loaded at all.

**6. Hooks: inject context yourself.** A `SessionStart` hook can print text (for example, open tickets) that is added to context at startup, after `/clear`, or after compaction.

### claude.ai (the chat app)

- **Memory** is saved as topics while you chat. You can view and edit them in settings. On paid plans Claude periodically merges duplicates and archives stale lines.
- **Chat search** is retrieval (RAG): Claude calls a search tool over past chats and cites them. It is not a summary that is always loaded.
- **Projects** each have their own memory and never see other projects. **Incognito** chats are not saved or remembered.

### Claude API (for building your own agent)

**Memory tool.** Claude gets a `/memories` folder it can `view`, `create`, `str_replace`, `insert`, `delete` and `rename`. Your code decides where those files really live (disk, S3, a database). Claude is told to check `/memories` before starting, because it may have been interrupted.

```python
resp = client.messages.create(
    model="claude-opus-5-5",
    max_tokens=4096,
    tools=[{"type": "memory_20250818", "name": "memory"}],
    messages=[{"role": "user", "content": "Continue the migration"}],
)
# Claude replies with tool calls such as:
# {"command": "view", "path": "/memories"}
# {"command": "create", "path": "/memories/migration.md", "file_text": "Done: users table..."}
# Your code runs them against real storage and returns the result.
```

**Context editing** (beta) automatically deletes old tool results once input passes a threshold (default 100K tokens, keeping the last 3). **Server-side compaction** (beta) summarizes the conversation into a readable `compaction` block once input passes a trigger (default 150K tokens). **Prompt caching** makes resending the fixed prefix about 10x cheaper. Most current models support a **1M-token** window.

All of this follows Anthropic's own guidance in [Effective context engineering for AI agents](https://www.anthropic.com/engineering/effective-context-engineering-for-ai-agents). Treat context as a limited **attention budget**. Load just in time. Compact. Take structured notes. Isolate work in sub-agents.

## How OpenAI Codex and ChatGPT do it

Codex keeps memory in three places: **AGENTS.md files** for rules, **auto-compaction** for long sessions, and an opt-in **Memories** feature that summarizes past chats into local files.

**1. AGENTS.md: rules you write.** Codex walks from the git root down to your current folder and takes at most one file per folder. It joins them root-first, so the closest file wins. An `AGENTS.override.md` replaces the `AGENTS.md` next to it. The combined text is capped at 32 KiB by default.

```
~/.codex/AGENTS.md            <- global, your personal defaults
repo/AGENTS.md                <- whole project
repo/services/api/AGENTS.md   <- only when working in api/ (read last, wins)
```

**2. Compaction: summarizing the session.** When the chat nears a token limit, Codex replaces old turns with a summary and keeps going. You set the threshold in `~/.codex/config.toml`:

```toml
model_auto_compact_token_limit = 64000   # summarize once history passes this
project_doc_max_bytes = 32768            # AGENTS.md size cap
```

**3. Sessions and Memories.** Every session is saved as a JSONL "rollout" under `~/.codex/sessions/`, so `codex resume --last` can reopen it word for word. The newer **Memories** feature (off by default) goes further. A background job waits until a chat goes idle, summarizes it, redacts secrets, and stores the result under `~/.codex/memories*/` for future sessions to use.

```toml
[features]
memories = true

[memories]
generate_memories = true
use_memories = true
disable_on_external_context = true   # skip chats that used MCP or web search
```

**ChatGPT** works the same way from the user's side. **Saved memories** are short facts that are always considered. **Reference chat history** lets it draw on past chats without replaying them in full. Projects can be fenced so they only see their own chats, and Temporary Chat neither reads nor writes memory.

**For API builders**, OpenAI moves state to the server. `previous_response_id` chains turns so you send only the new message. Compaction can be switched on per request:

```python
client.responses.create(
    model="gpt-5",
    previous_response_id=last.id,
    input="Now add tests",
    context_management=[{"type": "compaction", "compact_threshold": 200000}],
)
```

The compacted summary comes back as an **encrypted, opaque item**: you pass it along but cannot read it. That differs from Claude, where the summary is plain text you can inspect. The Agents SDK wraps all of this in `Session` objects (`SQLiteSession`, `OpenAIConversationsSession`).

## How other agents do it

The other coding tools copy the same recipe: a rules file plus some kind of index. The research frameworks experiment with memory the agent manages itself.

**Coding agents**

| Agent | Rules you write | Memory the agent writes | How it finds code |
| --- | --- | --- | --- |
| [Cursor](https://docs.cursor.com/context/rules) | `.cursor/rules/*.mdc`, each always on, matched by glob, picked by the model, or called with `@rule` | Auto "Memories" were [removed in 2.1](https://forum.cursor.com/t/custom-modes-and-memories-gone-in-2-1/143744); you export them into rules | Embedding index of the repo, synced with file hashes |
| [Windsurf](https://docs.windsurf.com/windsurf/cascade/memories) | `.windsurf/rules/`, `AGENTS.md` | Cascade Memories in `~/.codeium/windsurf/memories/`, per workspace, not committed | Embedding index + retrieval |
| [GitHub Copilot](https://docs.github.com/en/copilot/concepts/agents/copilot-memory) | `.github/copilot-instructions.md`, `*.instructions.md` with `applyTo:` | **Copilot Memory**: per repo, each fact cites code; facts that no longer match the code are ignored, unused ones expire after 28 days | GitHub code search |
| [Gemini CLI](https://github.com/google-gemini/gemini-cli/blob/main/docs/cli/gemini-md.md) | `GEMINI.md` (global, then project, then subfolders) | `save_memory` tool appends to `~/.gemini/GEMINI.md` | Reads files on demand |
| [Aider](https://aider.chat/docs/repomap.html) | `CONVENTIONS.md` via `--read` | None; old chat gets summarized by a cheaper model | **Repo map**: tree-sitter + PageRank picks the most important function signatures |
| [Cline](https://docs.cline.bot/prompting/cline-memory-bank) | `.clinerules` | "Memory Bank": a rule tells the agent to read and update six markdown files each task | Reads files on demand |

Two ideas here are worth borrowing. **Copilot's citations** let a memory check itself: "tests live in `/spec`" points at the folder, so if the folder disappears the memory is dropped. **Aider's repo map** fits a whole codebase's outline into about 1K tokens:

```
src/auth.py:
⋮
│def login(user, password):
│class Session:
│    def refresh(self):
src/db.py:
│def get_user(id):
```

The Cline Memory Bank is just a folder convention, which shows how far plain files can go:

```
memory-bank/
  projectbrief.md     # what we are building
  productContext.md   # why, for whom
  systemPatterns.md   # architecture decisions
  techContext.md      # stack, setup
  activeContext.md    # what I'm doing right now
  progress.md         # done / left to do
```

**Memory frameworks (for building your own agent)**

- **[MemGPT / Letta](https://docs.letta.com)** treats the window like RAM and storage like disk. Small labelled "core memory blocks" (for example `human`, `persona`) are always in the prompt. The agent edits them itself with tools like `core_memory_replace`. Everything else goes to searchable **recall** (chat log) and **archival** (vector) memory. Newer "sleep-time" agents tidy memory in the background.
- **[Mem0](https://arxiv.org/abs/2504.19413)** runs two LLM steps after each message. First it *extracts* candidate facts. Then, for each fact, it finds similar old memories and picks **ADD, UPDATE, DELETE or NOOP**. A graph variant stores facts as triples.
- **[Zep / Graphiti](https://arxiv.org/abs/2501.13956)** builds a **temporal knowledge graph**. Every fact has "valid from / valid until" dates, so a new fact *retires* an old one instead of erasing it. Search mixes embeddings, keyword (BM25) and graph hops.
- **[LangGraph / LangMem](https://langchain-ai.github.io/langgraph/concepts/memory/)** gives you the parts. A *checkpointer* saves each thread (short-term). A *Store* holds JSON memories by namespace such as `(user_id, "memories")` (long-term). LangMem adds tools to manage and search them.
- **[Generative Agents](https://arxiv.org/abs/2304.03442)** (Stanford, 2023) started the pattern. Every observation goes into a stream, and recall ranks memories by **recency + importance + relevance**. Periodic "reflections" turn many small memories into one insight.

Mem0's update step, simplified:

```python
new_fact = "User now uses Postgres 17"
similar = vector_db.search(new_fact, k=5)  # e.g. "User uses Postgres 15"
decision = llm(f"Old: {similar}\nNew: {new_fact}\nReply ADD, UPDATE, DELETE or NOOP")
# -> UPDATE: overwrite the old fact instead of storing a contradiction
```

## The approaches, one by one

The products above combine eight basic techniques. Each one answers "how does this text get back onto the desk?" in a different way.

**1. Instruction files (always loaded).** These are markdown files a human writes, loaded at the start of every session. Examples: `CLAUDE.md`, `AGENTS.md`, `GEMINI.md`, Cursor rules.

```markdown
# AGENTS.md
- Use pnpm, never npm
- Run `pnpm test` before saying a task is done
- API handlers live in src/api/, one file per route
```

**2. Agent-written notes (memory files).** The agent saves what it learned to a file and reads it back later. Examples: the Claude memory tool, Gemini's `save_memory`, Cline Memory Bank, Codex Memories.

```
agent: (fixes flaky test) -> writes memory/testing.md:
  "The e2e suite needs DB_URL set; flaky when run in parallel"
next session: reads memory/testing.md before touching tests
```

**3. Compaction (summarize and continue).** Near the limit, old turns are replaced by a summary. Used by Claude Code, Codex, Aider, Letta, and the OpenAI and Claude APIs.

```
[turn 1 ... turn 80]  (180K tokens)
        |  compact
        v
[summary: goal, decisions, files changed, open TODOs] + [last 5 turns]  (20K tokens)
```

**4. Context editing (drop stale tool output).** This keeps the conversation but deletes bulky old tool results, such as a 5,000-line file read 40 turns ago. It is cheaper than summarizing and loses less.

**5. Retrieval / RAG (search, then insert).** Chunks of code, docs or past chats are embedded as vectors. The closest matches to the current question are pulled in. Used by Cursor and Windsurf indexing, ChatGPT chat history, Mem0, and Letta archival memory.

```python
hits = index.search(embed("where do we validate JWTs?"), k=5)
prompt = system + "\n".join(h.text for h in hits) + user_msg
```

**6. Structural maps.** A compressed outline of the codebase, such as Aider's repo map (tree-sitter + PageRank), lets the model know what exists without reading every file.

**7. Knowledge graphs.** Facts are stored as `(entity) -[relation]-> (entity)` with time stamps (Zep/Graphiti, Mem0 graph). They answer "what changed?" and "who owns what?" better than vector search.

```
(api-service) -[uses]-> (Postgres 15)   valid 2025-01 .. 2026-06
(api-service) -[uses]-> (Postgres 17)   valid 2026-06 .. now
```

**8. Sub-agents (context isolation).** A big job such as "search the codebase" goes to a helper with its own fresh window. Only its short answer comes back, so the main window stays clean. Used by Claude Code subagents and Codex tasks.

Two cheap habits support all of these. **Just-in-time loading** means the agent keeps file *paths* in memory and reads the file only when needed. **Prompt caching** makes the always-loaded part cheap to resend.

## Comparison and trade-offs

The core trade-off is **control versus automation**. Files you write are exact and easy to review, but they only hold what someone typed. Automatic memory captures more, but it can go stale, contradict itself, or recall the wrong thing.

| Approach | Who writes it | Best for | Main weakness | Token cost | Easy to inspect? | Used by |
| --- | --- | --- | --- | --- | --- | --- |
| Instruction files | Human | Team rules, commands, conventions | Goes stale; always costs tokens | Fixed, every turn | Yes, it's in git | Claude Code, Codex, Gemini CLI, Cursor, Copilot |
| Agent-written notes | Agent | Lessons learned across sessions | Agent may save noise or wrong facts | Small index + on-demand reads | Yes, plain files | Claude auto memory and memory tool, Codex Memories, Gemini, Cline |
| Compaction | Agent (summary) | Very long single tasks | Details lost in the summary | Drops a lot, once | Readable (Claude) or encrypted (OpenAI) | Claude Code, Codex, Aider, both APIs |
| Context editing | Rule-based | Tool-heavy loops | Old output is gone if needed again | Saves a lot, no LLM call | Yes | Claude API |
| Retrieval (vectors) | Indexer | Big codebases, many past chats | Misses exact names; may pull the wrong chunk | Only what matches | Hard | Cursor, Windsurf, ChatGPT, claude.ai chat search, Letta |
| Structural map | Parser | Knowing where things are | Shows signatures, not behaviour | ~1K tokens | Yes | Aider |
| Knowledge graph | LLM extractor | Facts that change over time, relations | Complex to run; extraction errors | Only what matches | Medium | Zep/Graphiti, Mem0 graph |
| Self-editing blocks | Agent | Long-lived assistant with a persona | Agent can overwrite good memory | Fixed block size | Yes | Letta/MemGPT |
| Sub-agents | None (isolation) | Search and research side tasks | Parent sees only the summary | Main window stays small | Only via the report | Claude Code, Codex |

Four things tend to go wrong, whatever the approach:

- **Staleness.** A memory says "tests are in `/spec`" after they moved. Fixes: Copilot checks citations against the code, Zep marks old facts invalid, Copilot also expires memories after 28 days.
- **Contradiction.** "Uses Postgres 15" and "uses Postgres 17" are both stored. Fix: Mem0's UPDATE/DELETE step, or one fact per file so it can be edited.
- **Context rot.** Too much loaded memory dilutes attention. Fix: keep always-loaded files short and load the rest just in time.
- **Trust and privacy.** Memory hidden in a database is hard to audit. That is why Cursor dropped auto memories and most coding tools steer teams back to **committed files**.

## Which approach to pick

Start with files and compaction, and add search or graphs only when files stop scaling. That is the path the main coding agents settled on.

| If you need... | Use | Example |
| --- | --- | --- |
| The agent to follow team rules every time | Instruction file | `CLAUDE.md` / `AGENTS.md` with commands and conventions |
| The agent to learn from its own mistakes | Agent-written notes with an index | `memory/MEMORY.md` + one file per fact |
| One task longer than the window | Compaction + context editing | `/compact`, or the API `compact` and `clear_tool_uses` settings |
| Answers from a large codebase or archive | Retrieval or a repo map | Embedding index, Aider-style map |
| Facts about users that change over time | Mem0-style update, or a temporal graph | ADD/UPDATE/DELETE, Zep |
| A clean main window during big searches | Sub-agents | "Explore the repo and report back in 200 words" |

### A minimal memory you can build in 30 lines

This copies the Claude Code pattern: a small index that is always loaded, plus fact files read on demand. It works with any LLM.

```python
from pathlib import Path

MEM = Path("memory")
MEM.mkdir(exist_ok=True)
INDEX = MEM / "MEMORY.md"

def remember(slug: str, summary: str, body: str):
    """Save one fact per file and add one line to the index."""
    (MEM / f"{slug}.md").write_text(body)
    lines = [l for l in INDEX.read_text().splitlines() if f"({slug}.md)" not in l] if INDEX.exists() else []
    lines.append(f"- [{slug}]({slug}.md): {summary}")
    INDEX.write_text("\n".join(lines))

def recall(slug: str) -> str:
    """Tool the model calls when an index line looks relevant."""
    return (MEM / f"{slug}.md").read_text()

def build_prompt(rules: str, history: list[str], max_turns: int = 20) -> str:
    index = INDEX.read_text() if INDEX.exists() else "(no memories yet)"
    recent = history[-max_turns:]               # crude compaction: keep the tail
    return f"{rules}\n\n## Memory index\n{index}\n\n## Recent turns\n" + "\n".join(recent)

remember("pkg-manager", "repo uses pnpm", "Use pnpm, never npm. Lockfile is pnpm-lock.yaml.")
print(build_prompt("You are a coding agent.", ["user: add a dependency"]))
```

To grow it, give the model `remember` and `recall` as tools so it decides what to save. Replace the "keep the tail" line with an LLM summary of the dropped turns. Add a date to each fact so stale ones can be reviewed.

## Sources

Research agents read the official docs in December 2026. Details change fast, so check the docs before relying on an exact setting name or default.

**Claude:** [Claude Code memory](https://code.claude.com/docs/en/memory) · [Context window](https://code.claude.com/docs/en/context-window) · [Sub-agents](https://code.claude.com/docs/en/sub-agents) · [Skills](https://code.claude.com/docs/en/skills) · [Hooks](https://code.claude.com/docs/en/hooks) · [Memory tool](https://platform.claude.com/docs/en/agents-and-tools/tool-use/memory-tool) · [Context editing](https://platform.claude.com/docs/en/build-with-claude/context-editing) · [Compaction](https://platform.claude.com/docs/en/build-with-claude/compaction) · [Prompt caching](https://platform.claude.com/docs/en/build-with-claude/prompt-caching) · [Chat search and memory](https://support.claude.com/en/articles/11817273-use-claude-s-chat-search-and-memory-to-build-on-previous-context) · [Effective context engineering](https://www.anthropic.com/engineering/effective-context-engineering-for-ai-agents)

**OpenAI:** [AGENTS.md in Codex](https://learn.chatgpt.com/docs/agent-configuration/agents-md) · [Codex Memories](https://learn.chatgpt.com/docs/customization/memories?surface=app) · [Codex config reference](https://developers.openai.com/codex/config-reference) · [API compaction](https://developers.openai.com/api/docs/guides/compaction.md) · [Agents SDK sessions](https://openai.github.io/openai-agents-python/sessions/) · [Memory in ChatGPT](https://help.openai.com/en/articles/8590148-memory-in-ChatGPT) · [Agentic AI Foundation / AGENTS.md](https://openai.com/index/agentic-ai-foundation/)

**Others:** [Copilot Memory](https://docs.github.com/en/copilot/concepts/agents/copilot-memory) · [Building agentic memory for Copilot](https://github.blog/ai-and-ml/github-copilot/building-an-agentic-memory-system-for-github-copilot/) · [Windsurf Memories](https://docs.windsurf.com/windsurf/cascade/memories) · [Cursor rules](https://docs.cursor.com/context/rules) · [Gemini CLI GEMINI.md](https://github.com/google-gemini/gemini-cli/blob/main/docs/cli/gemini-md.md) · [Aider repo map](https://aider.chat/docs/repomap.html) · [Cline Memory Bank](https://docs.cline.bot/prompting/cline-memory-bank) · [Letta docs](https://docs.letta.com) · [MemGPT paper](https://arxiv.org/abs/2310.08560) · [Mem0 paper](https://arxiv.org/abs/2504.19413) · [Zep paper](https://arxiv.org/abs/2501.13956) · [LangGraph memory](https://langchain-ai.github.io/langgraph/concepts/memory/) · [Generative Agents paper](https://arxiv.org/abs/2304.03442)

Not confirmed against current docs: Cursor's exact rule frontmatter fields, Codex's `/compact` internals, and how ChatGPT injects memory into the prompt.
