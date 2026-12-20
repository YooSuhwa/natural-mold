# Moldy home

A signed-in user starts a conversation on the home page and returns to the same conversation after opening the agent directory.

## Sub-features

- Responsive empty home at 320, 390 and 1440 pixels.
- First message, reply, reload and follow-up on the same main conversation.
- Queue edit capability and three Office skill states match the owner response. Opening the document panel submits no command.
- The managed agent stays out of the directory.

## How to get to it (user POV)

Open the home page. Choose the scripted model, send a message, reload and send a follow-up. Open the agent directory and go back.

## Driving it with verify-moldy

Run `node .agents/skills/verify-moldy/scripts/drive.mjs moldy-main --run <RUN_ID>` on a fresh fixture. Check the two submissions and stored messages alongside the screenshots.

## Gotchas

The fixture must have no previous main conversation. The journey checks application behavior with scripted replies and does not evaluate a live model.

Use `moldy-settings` on the same fixture to verify the localized organization switch at `/settings/organization`, restricted home and reset to inherited defaults.

Run `moldy-private` after `moldy-main` on the same scripted fixture. It checks a temporary text reply, an empty duplicate tab, same-tab recovery, explicit closure, and the unchanged main address. Use only the synthetic marker in this journey because the verification runner captures test screens.

Run `moldy-choices` on a separate fresh fixture. The journey creates a personal scheduling agent, selects it in the first message, restores the selection after a deletion, and checks the binding sent after a reload. It also exercises the existing @ list by accessible option and checks the resulting text. The reply comes from the scripted model. The selected identity is verified separately on both outgoing commands.
