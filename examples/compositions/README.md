# Executors that use the standard services, with no Agent

- `analyst.py`: Workspace and Model. Summarises files, several at once.
- `word_count.py`: Auth and MCP. Calls a credentialed outside tool without ever holding the secret.
- `script_runner.py`: Workspace and Sandbox. Saves a script, runs it, and reads back what it wrote.

`tests/test_compositions.py` runs them on the real service programs in one process, with a scripted model, a real MCP server
process and the `process` Sandbox driver. It then runs each scenario once for every commit with the Worker lost right after it.
They are not packaged yet and have not run on an Engine server.

## Traces

Recorded from those runs. Commits that change nothing are left out, so the numbers have gaps.

### word_count: normal

```
  3  Program        reads; asks acquireCredential
  4  Auth           reads; answers acquireCredential: ok
  5  Program        reads; asks invoke
  8  MCP            reads; records its intent
  9  MCP            answers invoke: ok
 10  Program        reads; answers count: ok
```

### word_count: the Worker is lost right after MCP commits its intent (8)

```
  3  Program        reads; asks acquireCredential
  4  Auth           reads; answers acquireCredential: ok
  5  Program        reads; asks invoke
  8  MCP            reads; records its intent
  9  MCP            answers invoke: uncertain
 11  Program        reads; answers count: uncertain
```

### analyst: normal

```
  3  Program        reads; asks read
  4  Workspace      reads; answers read: ok
  5  Program        reads; asks infer
  8  Model          reads; answers infer: ok
  9  Program        reads; answers analyse: ok
```

### script_runner: normal

```
  3  Program        reads; asks write
  4  Workspace      reads; answers write: ok
  5  Program        reads; asks run
  8  Sandbox        reads; asks attach
 10  Workspace      reads; answers attach: ok
 11  Sandbox        reads; records its intent
 12  Sandbox        answers run: ok
 14  Program        reads; asks read
 17  Workspace      reads; answers read: ok
 18  Program        reads; answers run: ok
```
