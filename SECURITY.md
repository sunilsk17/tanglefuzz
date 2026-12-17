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

## Disclosure policy for framework bugs

This policy covers bugs that tanglefuzz finds in third-party frameworks, whether you
find them or the project does.

- **Private first.** If an interleaving makes data cross a session, user, `thread_id` or
  tenant boundary, bypasses a tool-approval or human-in-the-loop gate, or misroutes
  credentials or traces, report it through that project's own security channel (its
  SECURITY.md, or GitHub private advisories), not in a public issue here or upstream.
  Security-relevant findings are kept out of public bug lists, including
  [docs/BUGS.md](docs/BUGS.md) and [docs/FINDINGS.md](docs/FINDINGS.md), and the
  maintainers get up to 90 days before disclosure.
- **Public issue** for ordinary concurrency bugs within one session (lost updates, stale
  reads, reorderings, crashes, hangs). A good report gives the framework and Python
  versions, a single-file repro with a scripted model, the schedule file and the one-line
  replay command, expected versus observed behaviour, and a link to the documentation
  that states the intended guarantee.
- **One bug per issue.** No public issue names a security-relevant finding before
  disclosure. Each entry in [docs/BUGS.md](docs/BUGS.md) links to its upstream issue and
  its status.

## Supported versions

tanglefuzz has not had a release yet; 0.1.0 will be the first. Until then, fixes go to the
`main` branch.
