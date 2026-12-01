FROM --platform=linux/amd64 docker.io/library/maven:3.9-eclipse-temurin-21@sha256:99e61abcff91a9b1333463bd8451fb18495d6eba9250ac66a338b518f8278320
RUN apt-get update && apt-get install -y --no-install-recommends git ca-certificates tar gzip python3 \
    && rm -rf /var/lib/apt/lists/*

ARG REPOSITORY_URL=https://github.com/jenkinsci/script-security-plugin
ARG BASE_COMMIT=dd9b8bbf717d49e6995629d8067d3b0fd600452b
WORKDIR /app

# Keep only the pinned base commit, with no upstream remote or other refs.
RUN git init . \
    && git remote add origin "$REPOSITORY_URL" \
    && git fetch --no-tags --depth 1 origin "$BASE_COMMIT" \
    && git checkout --detach FETCH_HEAD \
    && git remote remove origin \
    && rm -f .git/FETCH_HEAD \
    && test "$(git rev-parse HEAD)" = "$BASE_COMMIT" \
    && test "$(git rev-list --all --count)" -eq 1 \
    && test -z "$(git for-each-ref refs/heads refs/remotes refs/tags)" \
    && test -z "$(git remote)" \
    && test -z "$(git status --porcelain --untracked-files=all)" \
    && git config --global --add safe.directory /app
RUN mvn -B -ntp -Dspotbugs.skip=true -Dtest=ScriptApprovalNoteTest \
        -Dsurefire.failIfNoSpecifiedTests=false test \
    && git clean -fdx && test -z "$(git status --porcelain --untracked-files=all)"
CMD ["sleep", "infinity"]
