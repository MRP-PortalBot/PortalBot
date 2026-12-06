# Phase 6 development and Beta handoff

Phase 6 changes reuse the Core Beta schema and the existing guild-scoped configuration dashboard. The delivery is a partial implementation. Owner acceptance is pending.

## Available in Beta after module activation

| Module | Workflow |
| --- | --- |
| Applications | /apply and /applications in the invoking guild, versioned multiple forms, validated question types, private resumable drafts, review and submission, withdraw/discard, requests and replies for additional information, and database-backed staff decisions via /application-review. Administrators can upload JSON drafts, choose starter templates and explicitly publish or pause a version. |
| Guides | Upload versioned JSON guides, preview and explicitly publish in Discord. /guide browses active public, members and staff guides, with optional whole-guide acknowledgment per version. |
| Galleries | /gallery submit and Submit to Gallery for the contributor's own attachments. Retains originals, generates thumbnails, deduplicates by digest, and queues submissions for private staff review. /gallery view browses approved entries. |
| Map Markers | /map submit stores private review submissions tied to the active season and default Realm. Staff may review and explicitly publish. /map view lists public dimension-scoped markers and /map mine lists the caller's private submissions. |
| Website Integration | Displays existing platform approvals and supports a read-only content preview for approved features. Website application eligibility is scoped to Coastal Craft. |

Use /configure to find the module, select Wizard, and enable it through the review screen. Existing settings, commands and records remain in place. The version 3 migration adds two form-key fields, a guild/form publication uniqueness index, and two draft progress fields to existing tables.

## Legacy evidence and infrastructure

The Coastal Craft Beta data contains an archived form with generic field labels, 77 existing applications, ten gallery collections, four gallery entries, six marker-question records and 25 markers. The Core snapshot has no Coastal guides or guide acknowledgments. Existing data stays intact and no historical content is replayed. The Captain’s Apps Script loads the live question labels and form text from its private content sheet. The read-only source sheet supplied the live headings, reference instructions, and all 15 prompts. A recovered version is stored as a reviewable Beta draft. Review routing and onboarding settings still require compatibility work before activation.

The public CoastalCraft/coastalcraft.github.io repository uses static GitHub Pages content and season-scoped gallery assets. Production and its deployed Apps Script are outside Beta. A separately authorized test site or repository, a trusted test backend with callback URL registered for a Beta Discord OAuth app, and securely configured test credentials are needed for end-to-end website work. No production credentials, deploys, requests or content are used.

## Open development items

- Application cross-community dashboard and MRP Realm channel linking, public entry panels, approved site intake, staff review routing and notes, automated approval, notifications, invitations and onboarding, contextual eligibility controls, and full parity with Coastal review and onboarding.
- Guide season assignment and copy-forward, hierarchical or role-gated content, section and page completion, persistent panels, progress and staff tracking, reminders, and completion actions.
- Gallery collection management and moderation policies, Realm Stories and forum integrations, richer browsing and contributor workflows, synchronized removal and timed archive.
- Map questionnaire and category configuration, richer ownership and filters, nearby search, and map integration.
- Website outbound synchronization, history, retries, and backend integration. Module setup needs additional settings coverage.

## Owner acceptance checks

1. Choose a Phase 6 module from /configure and verify it starts disabled.
2. In an enabled test guild, publish a draft form, start a private application, exit and resume it, and verify a second staff decision cannot overwrite the first.
3. Confirm a guide acknowledgment is tied to its published version and private guides stay out of public previews.
4. Submit a screenshot twice and verify the duplicate is rejected. Check that an unreviewed marker is visible only in the owner and reviewer workflows.
5. Verify public previews omit private content and that no Beta workflow writes to the production website.
