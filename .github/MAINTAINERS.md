# Maintainer scoring guide (20 seconds)

Every merged PR in `imagine-art` earns points on [oss.imagine.art](https://oss.imagine.art) from its `impact:*` label.
A bot labels each PR automatically when it is opened or updated. You only step in when the bot got it wrong.

## The labels

| Label | Points | Use it for |
| :--- | ---: | :--- |
| `impact:trivial` | 50 | Docs, typos, comments, config, tiny one-line tweaks |
| `impact:small` | 150 | A narrow fix or small polish, few or no tests |
| `impact:medium` | 450 | A real bug fix with regression tests, or a solid multi-file fix |
| `impact:large` | 1,000 | A new block, tool or capability with tests and docs |
| `impact:bounty` | 2,000 | Closes a designated `bounty` issue or fixes a security hole |
| `impact:standout` | +300 | Add on top for exceptional craft. Use rarely |
| `no-points` | 0 | Revert, duplicate, sniped PR, or one piece of a split PR |
| `confirmed-bug` | +150 | On an issue: the reporter gave exact repro steps and it is real |
| `helpful-review` | +100 | Reserved for reviews that caught a real bug |

Commits earn nothing. Lines of code earn nothing. Only the merged outcome counts.

## Your three overrides

1. **Bot under-scored it?** Remove the bot's `impact:*` label and add the right one. The bot never overwrites a label a human added.
2. **PR split into pieces?** Several small PRs from one author fixing the same thing in the same area within 7 days: keep one with the combined tier, label the rest `no-points`.
3. **Spam, fake tests or a sniped PR?** Close it, or label it `no-points` if already merged. Tests like `assert True` count as no tests.

## Bug reports

Add `confirmed-bug` to an issue only when it has the exact command, the actual output and the expected output on `main`.
If the reporter also fixes it themselves, they get 50 for the report instead of 150, so filing an issue right before a PR gains nothing.

## Changing your mind later

Labels can be changed any time, even after merge. The leaderboard picks up the new label on its next sync (about 5 minutes).
