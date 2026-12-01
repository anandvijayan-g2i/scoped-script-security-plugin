FROM --platform=linux/amd64 python@sha256:229a2c5bfa27522db7815ea81f9bed70af17ccb9de9fc7ad142b1877b5830d36 AS verifier-python
FROM --platform=linux/amd64 docker.io/library/maven:3.9-eclipse-temurin-21@sha256:99e61abcff91a9b1333463bd8451fb18495d6eba9250ac66a338b518f8278320
COPY --from=verifier-python /usr/local /usr/local
RUN apt-get update && apt-get install -y --no-install-recommends util-linux python3 && rm -rf /var/lib/apt/lists/*
# Fill /root/.m2 so the offline verifier can build: core extension, plugins, test deps, jenkins.war, surefire provider.

# Install verifier-only dependencies and compiled helpers in /opt/verifier-assets.
# Keep only submitted tests, fixtures, and helper sources under /tests.
RUN mkdir -p /app \
    && install -d -m 0700 /opt/verifier-assets
COPY . /tests/
RUN git init /tmp/warm && cd /tmp/warm \
    && git fetch --depth 1 https://github.com/jenkinsci/script-security-plugin dd9b8bbf717d49e6995629d8067d3b0fd600452b \
    && git checkout FETCH_HEAD \
    && cp /tests/baseline/pom.xml pom.xml \
    && mvn -B -ntp -Dspotbugs.skip=true -Dtest=ScriptApprovalNoteTest \
           -Dsurefire.failIfNoSpecifiedTests=false test \
    && cd / && rm -rf /tmp/warm
RUN chmod 0700 /tests
WORKDIR /
CMD ["sleep", "infinity"]
