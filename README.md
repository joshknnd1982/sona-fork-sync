# sona-fork-sync

Keeps my copies of [sona-linux](https://github.com/sona-linux) current.

Every Monday at 13:17 UTC, and whenever it is run from the Actions tab, it:

- forks any new repository
- adds new branches and tags, and moves branches forward
- copies new releases and their files

It never force-pushes or deletes anything that was finished. The result of the
last run is in STATUS.md. A run with problems is marked failed, including when
sona-linux can no longer be reached, and GitHub normally emails you about it.

## One-time setup

1. Create a classic token with the `public_repo` and `workflow` scopes:
   https://github.com/settings/tokens/new?scopes=public_repo,workflow&description=sona-fork-sync
2. Save it as a repository secret named `SYNC_TOKEN`:
   https://github.com/joshknnd1982/sona-fork-sync/settings/secrets/actions/new

When the token expires, make a new one and replace the secret.
