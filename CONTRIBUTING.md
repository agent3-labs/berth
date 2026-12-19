# Contributing

Thank you for helping with Berth. Issues and pull requests are welcome.

## Before you start

Open an issue first for anything bigger than a small fix, so the change can
be talked through before the work is done. Bug reports are most useful with
the output of `berth status`, the Docker version, and what you expected to
happen. Take out domains, addresses and secrets before you post.

## Making a change

1. Branch from `dev`. `dev` takes pull requests; `prod` moves only when `dev`
   is merged into it, and servers follow `prod`.
2. Keep the code readable. One idea per function, named for what it does, and
   a comment only where the code cannot say it. `scripts/berth.py` uses only
   Python's standard library, and the extension has no build step. Keep both so.
3. Keep the repository generic. No address, domain, password or app of a real
   machine belongs in it, in examples and tests included.
4. Run the checks before you open the pull request:

   ```sh
   python3 -m py_compile scripts/berth.py templates/core/status-agent/agent.py
   for script in setup.sh scripts/*.sh; do sh -n "$script"; done
   cd extension && npm ci && npm test && npm run check
   ```

   The extension has tests; add or change one for what you changed there. The
   `berth` command has none yet, so say in the pull request how you tried it.
5. If a change alters what a user sees or does, change the README in the same
   pull request.

## Commits

Write the subject as `type(scope): what changed`, in the imperative, for
example `fix(backup): back up Traefik's certificates`. Types in use: `feat`,
`fix`, `docs`, `test`, `refactor`, `build`, `ci`.

## License

Berth is licensed under the [Apache License 2.0](LICENSE). By contributing,
you agree that your contribution is licensed under the same terms.
