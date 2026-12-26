# .github

## CI runners: private repos run on the Mac Mini

GitHub-hosted runners cost money on private repos, so the org's Actions budget is **$0** (stop-usage on). The rule:

| Repo | Runner | Why |
|---|---|---|
| private | `runs-on: [self-hosted, pr-shared]` (PR checks, no secrets) or a trusted per-repo container for deploys | zero GitHub spend |
| public | `ubuntu-latest` is fine | GitHub-hosted minutes are free on public repos |

**New private repo checklist**

1. New workflow: pick the org template "Console Labs CI (self-hosted)" (Actions tab, "New workflow"), or set `runs-on: [self-hosted, pr-shared]` yourself. Every private repo can already target the pool; no ops ticket needed.
2. Never write `ubuntu-latest` / `macos-latest` / `windows-latest` in a private repo. With the $0 budget the job dies once the included minutes are gone, and it costs money before that.
3. The pool image is Debian slim: bash, git, jq, python3, curl, tar, unzip. `setup-node` / `pnpm/action-setup` bring node and pnpm. No `gh`; use curl against the REST API. macOS apps: follow [docs/macos-app-ci.md](docs/macos-app-ci.md) and the org template "Console Labs macOS app CI"; their jobs run in the Mini's macOS VM (`macos-ui`, `macos-build`), never on the host.
4. Deploys with secrets do not run on the pool. Ask ops for a trusted container (`gh-runner-container` in ops-toolkit).

A weekly scan (`hosted-drift` in ops-toolkit `tools/gh-runner-pr-pool`) lists private repos still on hosted labels.

## actions/same-tree: do not test the same files twice

After a merge, the default branch often holds exactly the files that the pull request tested. This action says so with the output `tested` (`true` or `false`). Any doubt is `false`, and it never fails the job. It needs Linux with bash, curl and jq.

```yaml
permissions:
  contents: read         # the trees and the distance to the base
  actions: read          # the runs and their jobs
  pull-requests: read    # the pull request of the commit and its history
steps:
  - id: tree
    uses: consolelabs/.github/actions/same-tree@main
    with:
      workflow: ci.yml   # file name of the workflow that ran the tests
      jobs: |            # every test job you leave out, as the run shows it
        ci / test
```

Without one of the three permissions a private repo always gets `false`. The conditions and a full caller: [docs/macos-app-ci.md](docs/macos-app-ci.md), "No second test after the merge". Tests: `python3 actions/same-tree/test/test_same_tree.py` and `python3 actions/same-tree/test/test_mac_ci_ifs.py`.
