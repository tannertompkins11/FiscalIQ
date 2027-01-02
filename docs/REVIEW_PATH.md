# One review path for the open pull requests

Proposal of 2 January 2027. The owner decides. Nothing was closed, retargeted or merged.

## What is open

Twelve pull requests are open (#1, #2 and #4 to #13). They look like parallel work, but they are one line of history. Every branch in the repository, `main` included, is an ancestor of the 2 January commit. Check it with:

```sh
git fetch origin
for b in $(git branch -r --format='%(refname:short)' | grep /); do git merge-base --is-ancestor $b origin/claude-development && echo "contained  $b" || echo "NOT        $b"; done
```

So closing the older pull requests loses no commit, no author and no audit note.

## Proposal

1. Keep **one** pull request, #2 (`claude-development`), and retarget it from `gpt-development` to `main`. It then shows the whole difference.
2. Close #1 and #4 to #13 as contained in #2. Keep their branches until the merge, and their discussions as the record.
3. Review #2 in the order below, not as one difference. Each step has its own audit note.
4. Merge with a merge commit. A squash would erase who wrote and who audited each step.
5. Afterwards use one short branch per day into `claude-development`, audited there, instead of a pull request on top of another.

| Step | Migrations | Audit note |
|---|---|---|
| Ingestion, mappings, API | 0002-0004 | AUDIT_DEC24 |
| Program funding, recipient windows, versions | 0005, 0006 | AUDIT_DEC25 |
| Fund codes and enacted laws | 0007, 0008 | AUDIT_DEC26 |
| Reviewer logins, appropriations | 0009-0012 | AUDIT_DEC27 |
| Quarantine, cited bills to awards | 0013-0015 | AUDIT_DEC28 |
| Quarterly lines, source pages, cases | 0016-0018 | AUDIT_DEC29 |
| Recipient families | 0019, 0020 | AUDIT_DEC30 |
| Funding controls, redesign | 0021, 0022 | AUDIT_DEC31 |
| Paging, refused refreshes | 0023 | AUDIT_JAN01 |
| Supporting records | 0024 | open |

## Before a merge

- The hosted checks pass on the exact commit.
- The owner has read the [publication gate](PUBLICATION_GATE.md). A merge is not approval to publish real records.
- Migrations already on `main` are never edited afterwards. Changes go into a new one.
