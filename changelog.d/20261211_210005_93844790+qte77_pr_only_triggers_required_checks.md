### Changed

- CI: the Test and Lint MD and Links workflows no longer run on every push to `main`, since every change reaches `main` as a squash-merged PR that already ran them. Each now runs weekly instead, which keeps the badges, the uv cache, the dependency audit and the link check current. CodeQL still runs on push. CONTRIBUTING's release steps now say how to start the bump PR's checks, which wait for approval.
