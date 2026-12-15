# Running the upstream document skills locally

This opt-in development runner uses the original Hangeul Gosu, ProXLSX and Slide Master
repositories at the commits in `build.sh`. Their source trees and upstream instructions
are read-only. The Moldy marketplace entry point, generated Python programs, authentication,
review, metadata and artifact ledger are separate. The host never imports generated code.

Build with a local pinned Hangul engine image (Python 3.12 with the existing dependencies
and rhwp), a local checkout of Hangeul Gosu, Docker, Git, curl and uv. For Apple Silicon
the command is

```sh
docker tag "$DOCUMENT_HANGUL_IMAGE" moldy-hangul:studio-base
HWPX_STUDIO_DIR="$HOME/.agents/skills/hwpx-studio" \
BASE=moldy-hangul:studio-base PLATFORM=aarch64-manylinux_2_28 \
IMAGE_TAG=moldy-studio:local ./scripts/document-engines/studio/build.sh
export DOCUMENT_STUDIO_IMAGE="$(docker image inspect --format '{{.Id}}' moldy-studio:local)"
```

Use the equivalent x86_64 platform for a native x86_64 build. Keep the existing document
and revision switches and per-format engines enabled. Start the development API and workers
with the same image digest, update the three marketplace installations to 2.0.0 and attach
only the skills needed for each agent. The upstream SKILL.md is exposed as UPSTREAM.md.
The project entry point remains separate so updating a project does not edit the source.
The previous 1.x inputs still use the original fixed-template validator. Retain the previous
image while an approved operation is in progress. Changing it requires a fresh review.

Each run uses a fresh unprivileged container with a read-only root, no network, no volumes,
no application secrets and a size-limited temporary filesystem. Only named inputs from
the owning private chat are copied in. Review uses a separate container to render Hangul
pages. Publishing checks the signed review against the document bytes, source versions,
conversation, script, title and engine. A changed source requires reviewing the file again.
An Office package check does not verify every formula, chart or page layout. The standard
editor only edits supported targets. Complex objects and multiple worksheets may remain
read-only. Voice, remote assets, ad hoc software installation and external uploads are not
part of the offline environment.

Do not point this at the persistent document conversion service. Arbitrary authoring code
requires a disposable sandbox. Shared deployments and production are disabled for this
runner. Stop using the authoring image by removing DOCUMENT_STUDIO_IMAGE and restarting
the isolated stack. Existing versions and legacy rendering paths remain in storage.

## Private document helpers

Keep personal skill sources outside the repository and marketplace. Upload the original
package for each helper to the user's private skills and attach it to the intended agent.
Preserve the entire relative directory tree, including the license, templates and reference
files. Exclude generated Python bytecode. Check that the extracted files match the source.
If a writing profile references a sibling skill, install that dependency separately and
attach both. There is no need to change their SKILL.md files.

For diagram-design PNG exports, build a separate Chromium worker. This example uses ARM64.

```sh
PLATFORM=aarch64-manylinux_2_28 ./scripts/document-engines/diagram/build.sh
export DOCUMENT_DIAGRAM_IMAGE="$(docker image inspect --format '{{.Id}}' moldy-diagram:local)"
```

Restart the development API and workers with that digest. In a private chat, write inputs
under the conversation's `.moldy-work` with write_file. Use the attached skill's ordinary
execute_in_skill approval. Example commands for a diagram requested in a document are

```sh
python3 scripts/self_check.py "$OUTPUTS_DIR/.moldy-work/figure.html"
python3 scripts/verify-geometry.py "$OUTPUTS_DIR/.moldy-work/figure.html"
python3 scripts/export_png.py "$OUTPUTS_DIR/.moldy-work/figure.html" "$OUTPUTS_DIR/figure.png" 2
```

The development exporter copies only the approved script and one HTML file into a fresh
container. Chromium has no external network or host mounts. Use offline fonts and inline
graphics. The scale must be in the original 1–4 range. Select a fresh filename and pass
the resulting PNG by name to the studio after it has been saved. A missing worker or an
existing destination stops export. Room and OpenSandbox runs keep their own environment.
This worker applies only to PNG export. Other helpers use the existing skill executor.

Use image-generation 0.3.0 with a connected model. If a model supports the OpenAI-compatible
images/edits endpoint, add --reference followed by a filename already in this conversation.
The original stays in place. A rejected edit does not start a fresh generation.
