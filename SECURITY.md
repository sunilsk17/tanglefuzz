# Security policy

## Reporting a vulnerability

Please report security issues privately through GitHub's security advisories:
<https://github.com/sunilsk17/tanglefuzz/security/advisories/new>. Do not open a public
issue, discussion or pull request for them.

Report privately if a problem in tanglefuzz, or a framework bug found with it, can:

- make data cross a session, user, `thread_id` or tenant boundary;
- bypass a tool-approval or human-in-the-loop gate;
- misroute credentials or traces.

Please include the affected versions, a minimal repro (a schedule file and the replay
command are ideal) and what you observed.

## Framework bugs

If tanglefuzz finds such a bug in a third-party framework, report it to that project's
own security channel (its SECURITY.md, or GitHub private advisories) rather than in a
public issue here or upstream. I follow the same rule: security-relevant findings are
reported privately first, kept out of public bug lists, and given up to 90 days before
disclosure.

Ordinary concurrency bugs within one session (lost updates, stale reads, reorderings,
crashes, hangs) can go in a public issue.

## Supported versions

tanglefuzz has not had a release yet. Fixes go to the `main` branch.
