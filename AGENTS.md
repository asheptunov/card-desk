# Repository guidance

## Renderer parity

- Maintain [RENDERER_PARITY.md](RENDERER_PARITY.md) as the single record of Classic (Tk) and WebGL behavior. Read it before changing either interface, shared behavior visible in either view, or renderer packaging.
- Update the tracker in the same change. For a new feature or tweak, describe what users can do in each view, add or reopen the relevant checklist item, and give a concrete way to verify parity. For a change affecting both views, update the relevant item with the check performed. Include shortcuts, interaction details, performance and accessibility when affected.
- When closing a gap, check its existing item and record verification in both applicable views. Keep intentional differences visible with their agreed resolution. Move relevant branch-only items into the main checklist when they land.
- Keep the Classic implementation, launch path and install support available until the parity checklist is complete. Treat switching the default or retiring Classic as a separate migration decision.

## UI review

When creating or changing a user-facing interface, apply the shared UI review skill before delivery. For new UI rules, rule adjustments or banned phrases, update its canonical ruleset. Read and edit `~/.agents/skills/ui-review/SKILL.md` for those rules.
