import unittest

import yaml
from _support import API_ROOT


REPOSITORY_ROOT = API_ROOT.parent


class DeploymentContractTests(unittest.TestCase):
    def test_compose_uses_portable_single_process_layout(self):
        compose = (REPOSITORY_ROOT / "compose.yml").read_text(encoding="utf-8")

        self.assertIn('${ONTHESPOT_WEB_PORT:-6767}:6767', compose)
        self.assertIn("/root/.config/onthespot", compose)
        self.assertIn("ONTHESPOTCACHEDIR: /root/.config/onthespot/cache", compose)
        self.assertNotIn("network_mode: host", compose)

    def test_compose_pulls_by_default_and_builds_on_request(self):
        compose = (REPOSITORY_ROOT / "compose.yml").read_text(encoding="utf-8")
        compose_build = (REPOSITORY_ROOT / "compose.build.yml").read_text(encoding="utf-8")

        self.assertIn("image: ${ONTHESPOT_IMAGE:-moddroid94/ots-dl:latest}", compose)
        self.assertNotIn("build:", compose)
        # The entrypoint must start as root to make the data folders writable.
        self.assertNotIn("user:", compose)
        self.assertIn("PUID: ${PUID:-1000}", compose)
        self.assertIn("PGID: ${PGID:-1000}", compose)
        self.assertIn("image: onthespot:local", compose_build)
        self.assertIn("build:", compose_build)
        self.assertIn("pull_policy: build", compose_build)
        self.assertIn("ONTHESPOT_VERSION: ${ONTHESPOT_VERSION:-}", compose_build)

    def test_compose_passes_the_security_settings_blank_by_default(self):
        compose = yaml.safe_load((REPOSITORY_ROOT / "compose.yml").read_text(encoding="utf-8"))
        environment = compose["services"]["onthespot"]["environment"]

        for name in (
            "ONTHESPOT_ALLOWED_HOSTS",
            "ONTHESPOT_CORS_ORIGINS",
            "ONTHESPOT_FRAME_ANCESTORS",
            "ONTHESPOT_API_TOKEN",
        ):
            self.assertEqual(environment[name], f"${{{name}:-}}")

    def test_compose_build_matches_compose_apart_from_the_build(self):
        # compose.build.yml is used on its own, so it must keep every other
        # setting in compose.yml.
        compose, compose_build = (
            yaml.safe_load((REPOSITORY_ROOT / name).read_text(encoding="utf-8"))
            for name in ("compose.yml", "compose.build.yml")
        )
        for key in ("image", "build", "pull_policy"):
            compose["services"]["onthespot"].pop(key, None)
            compose_build["services"]["onthespot"].pop(key, None)

        self.assertEqual(compose_build, compose)

    def test_image_builds_ui_and_serves_it_from_fastapi(self):
        dockerfile = (REPOSITORY_ROOT / "Dockerfile").read_text(encoding="utf-8")

        self.assertIn("FROM --platform=$BUILDPLATFORM node:22-alpine AS ui-builder", dockerfile)
        self.assertIn("RUN npm install --no-audit --no-fund", dockerfile)
        self.assertIn("RUN npm run build", dockerfile)
        self.assertIn("uv sync --no-install-project --no-dev", dockerfile)
        self.assertIn("COPY --from=ui-builder /ui/dist /app/ui/dist", dockerfile)
        self.assertIn("ONTHESPOT_WEBUI_DIST=/app/ui/dist", dockerfile)
        self.assertIn("HEALTHCHECK", dockerfile)
        self.assertIn('ENTRYPOINT ["/usr/local/bin/entrypoint.sh"]', dockerfile)
        # The entrypoint drops root itself; a USER line would skip the folder fix.
        self.assertNotIn("USER appusr", dockerfile)
        self.assertIn(
            'CMD ["/app/.venv/bin/python", "-m", "uvicorn", "onthespot.main:app", "--app-dir", "/app/app", '
            '"--host", "0.0.0.0", "--port", "6767"]',
            dockerfile,
        )

    def test_image_version_comes_from_the_build(self):
        dockerfile = (REPOSITORY_ROOT / "Dockerfile").read_text(encoding="utf-8")
        workflow = (REPOSITORY_ROOT / ".github" / "workflows" / "docker-ci.yml").read_text(encoding="utf-8")

        # Blank by default, so a local build falls through to the version file.
        self.assertIn("ARG ONTHESPOT_VERSION=", dockerfile.splitlines())
        self.assertNotIn("ARG ONTHESPOT_VERSION=dev", dockerfile)
        self.assertIn("ENV ONTHESPOT_VERSION=$ONTHESPOT_VERSION", dockerfile)
        self.assertIn("ONTHESPOT_VERSION=${{ steps.version.outputs.version }}", workflow)
        self.assertIn('git describe --tags --match "v[0-9]*" --abbrev=7', workflow)
        self.assertIn("fetch-depth: 0", workflow)
        # :edge builds each night, not on each push: the nightly workflow
        # on the default branch calls this one and names the branch.
        self.assertIn("workflow_call:", workflow)
        self.assertIn("ref: ${{ inputs.ref }}", workflow)
        self.assertNotIn("branches: [fastapi-dev]", workflow)
        self.assertNotIn("\n  push:\n", workflow)

    def test_local_build_names_its_version_from_git(self):
        dockerfile = (REPOSITORY_ROOT / "Dockerfile").read_text(encoding="utf-8")
        dockerignore = (REPOSITORY_ROOT / ".dockerignore").read_text(encoding="utf-8")
        workflow = (REPOSITORY_ROOT / ".github" / "workflows" / "docker-ci.yml").read_text(encoding="utf-8")

        self.assertRegex(dockerfile, r"FROM --platform=\$BUILDPLATFORM alpine:3\.\d+ AS version\n")
        # The whole context, not source=.git, so a zip download still builds.
        self.assertIn("RUN --mount=type=bind,target=/src \\\n", dockerfile)
        self.assertNotIn("source=.git", dockerfile)
        self.assertIn("g describe --tags --match 'v[0-9]*' --abbrev=7", dockerfile)
        # An all-space build argument counts as blank, so git still names it.
        self.assertIn("v=$(printf '%s' \"$ONTHESPOT_VERSION\" | tr -d '[:space:]');", dockerfile)
        self.assertIn('echo "${v:-dev}" > /version', dockerfile)
        copy = "COPY --from=version /version /app/app/onthespot/_build_version\n"
        self.assertIn(copy, dockerfile)
        # Last, so a new commit rebuilds no layer after it.
        self.assertNotRegex(dockerfile.split(copy)[1], r"(?m)^(RUN|COPY|ADD) ")
        # The version stage mounts .git, so nothing may copy the whole
        # context into an image, and CI must not leave its token in .git.
        self.assertNotIn(".git", dockerignore.splitlines())
        self.assertNotRegex(dockerfile, r"(?m)^(COPY|ADD) (--\S+ )*\.(/|\s)")
        self.assertIn("persist-credentials: false", workflow)

    def test_private_runtime_data_is_excluded_from_image_context(self):
        dockerignore = (REPOSITORY_ROOT / ".dockerignore").read_text(encoding="utf-8")

        patterns = [line.strip() for line in dockerignore.splitlines() if line.strip() and not line.startswith("#")]
        # An allow-list: everything is out (otsdata, a music folder, any
        # untracked file) except the folders the build needs.
        self.assertEqual(patterns[0], "*")
        included = [index for index, pattern in enumerate(patterns) if pattern.startswith("!")]
        self.assertEqual({patterns[index][1:] for index in included}, {".git", "api", "ui", "docker"})
        # .git comes last, so no line can drop a file inside it: a branch
        # named fix/crash.log is a file under .git/refs.
        self.assertEqual(patterns[-1], "!.git")
        # Private files stay out of the source folders. Each line must come
        # after the folders' "!" lines, or those lines would let them back in.
        for private in ("**/.env", "**/.venv", "**/node_modules", "**/__pycache__"):
            self.assertIn(private, patterns)
            self.assertGreater(patterns.index(private), max(included[:-1]))
        self.assertNotIn("api/uv.lock", patterns)
        self.assertNotIn("ui/package-lock.json", patterns)

    def test_entrypoint_is_a_posix_script_with_lf_endings(self):
        # A CRLF shebang ("/bin/sh\r") stops the container from starting.
        entrypoint = (REPOSITORY_ROOT / "docker" / "entrypoint.sh").read_bytes()
        attributes = (REPOSITORY_ROOT / ".gitattributes").read_text(encoding="utf-8")

        self.assertTrue(entrypoint.startswith(b"#!/bin/sh\n"))
        self.assertNotIn(b"\r", entrypoint)
        self.assertIn(b'exec setpriv --reuid "$PUID" --regid "$PGID" --clear-groups "$@"', entrypoint)
        self.assertIn("*.sh text eol=lf", attributes.splitlines())

    def test_healthcheck_sends_the_token_cookie_the_gate_expects(self):
        from onthespot.http_guard import API_TOKEN_ENV, token_cookie_name

        dockerfile = (REPOSITORY_ROOT / "Dockerfile").read_text(encoding="utf-8")
        healthcheck = dockerfile.split("HEALTHCHECK", 1)[1].split("\n\n", 1)[0]
        scope = {"scheme": "http", "headers": [(b"host", b"127.0.0.1:6767")]}

        self.assertIn("'http://127.0.0.1:6767/system/rate-limit'", healthcheck)
        self.assertIn(f"os.environ.get('{API_TOKEN_ENV}', '').strip()", healthcheck)
        self.assertIn(f"'Cookie': '{token_cookie_name(scope)}=' + t", healthcheck)


if __name__ == "__main__":
    unittest.main()
