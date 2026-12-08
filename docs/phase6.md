# Phase 6 development and Beta handoff

Phase 6 uses the Core Beta schema and the existing guild-scoped configuration dashboard. Owner acceptance is pending.

## Available in Beta after module activation

| Module | Workflow |
| --- | --- |
| Applications | Private /apply, authorized Realm routes, cross-community /applications, persistent application panels, versioned form settings, private staff review, invitation retrieval and accepted-member onboarding. Outbound delivery remains subject to the Beta activation holds below. |
| Guides | Edit permanent and seasonal guides through Discord, preview and publish versions, browse nested sections, resume reading, and manage completion. The active season is resolved at browse time. |
| Galleries | Seasonal and permanent collections, Discord upload and context submissions, persistent forum and browsing buttons, live Realm Stories intake, moderation and 30-day recovery. Gallery browsing supports search, filters, sorting and full-resolution access. |
| Map Markers | Seasonal, Realm-scoped marker submissions with category questionnaires, ownership and visibility, staff moderation, and an interactive directory. Marker changes can queue approved website publication intents. |
| Website Integration | Platform approvals and feature activation, content selection, batch publication, previews, history and retries. Coastal Craft has a separate Discord OAuth intake service backed by the shared application workflow. |

Use /configure to find the module, select Wizard, and enable it through the review screen. Existing settings, commands and records remain in place. The version 3 migration adds two form-key fields, a guild/form publication uniqueness index, and two draft progress fields to existing tables.

## Legacy evidence and infrastructure

The Coastal Craft Beta data contains an archived form with generic field labels, 77 existing applications, ten gallery collections, four gallery entries, six marker-question records and 25 markers. The Core snapshot has no Coastal guides or guide acknowledgments. Existing data stays intact and no historical content is replayed. The Captain’s Apps Script loads the live question labels and form text from its private content sheet. The read-only source sheet supplied the live headings, reference instructions, and all 15 prompts. A recovered version is stored as a reviewable Beta draft. Review routing and onboarding settings still require compatibility work before activation.

The public CoastalCraft/coastalcraft.github.io repository uses static GitHub Pages content and season-scoped gallery assets. Production and its deployed Apps Script are outside Beta. A separately authorized test site or repository, a trusted test backend with callback URL registered for a Beta Discord OAuth app, and securely configured test credentials are needed for end-to-end website work. No production credentials, deploys, requests or content are used.

## Open development items

- Beta website hosting, credentials, OAuth registration and owner acceptance remain pending.
- Guide completion is available as an eligibility check for future attendance work.

## Owner acceptance checks

1. Choose a Phase 6 module from /configure and verify it starts disabled.
2. In an enabled test guild, publish a draft form, start a private application, exit and resume it, and verify a second staff decision cannot overwrite the first.
3. Confirm a guide acknowledgment is tied to its published version and private guides stay out of public previews.
4. Submit a screenshot twice and verify the duplicate is rejected. Check that an unreviewed marker is visible only in the owner and reviewer workflows.
5. Verify public previews omit private content and that no Beta workflow writes to the production website.

## Approved decision coverage

| Decision | Implemented | Remaining development |
| --- | --- | --- |
| 1. Universal applications | Guild-scoped versioned forms, per-setting setup and resumable applicant wizard | Owner verification |
| 2. Application entry methods | Community command, persistent panels and MRP channel routing | Coastal website entry in Phase 6.5 |
| 3. Destination membership | Any/member/nonmember policies, destination role checks and verified Minecraft eligibility at start and submit | Owner verification |
| 4. Acceptance and onboarding | Existing or generated invites, authenticated retrieval, pending onboarding and accepted identity role updates | Beta delivery hold and owner verification |
| 5. MRP community connections | Linked, instructions and closed routes, destination form approval and disconnection by either side | Registered test Realm and owner verification |
| 6. Review destinations | Text and forum routing, per-form reviewer roles, assignment, notes, decisions, reopen and history filters | Beta delivery hold and owner verification |
| 7. Form builder | Per-setting form editor, validated JSON import, typed and conditional questions, accent and optional verified gamertag autofill | Owner verification |
| 8. Applicant dashboard | Cross-community history, resume, withdraw, information replies, responses, reapplication and invitation retrieval | Beta delivery hold and owner verification |
| 9. Application automation | Manual or automatic eligible approval, delivery status and failure notification to approved review channels | Beta delivery hold and owner verification |
| 10. Templates and migration | Starter templates, form duplication, JSON export/import and immutable pinned versions | Owner verification of recovered Coastal draft before publication |
| 11. Community guides | Persistent panels, guild-scoped reading with four visibility policies, and optional application and onboarding requirements | Owner verification |
| 12. Seasonal and permanent guides | Active-season and historical browsing, planned-season drafts, copy-forward without evidence, hierarchical section and page editing, media, rules and guide references, and template import/export | Owner verification |
| 13. Acknowledgment | Reference, whole guide, section and required-page modes, reading resume, version- and season-specific evidence, configurable completion carry-forward, and opt-in completion actions | Beta delivery hold and owner verification |
| 14. Completion management | Staff dashboard and member, guide, season, role and status filters, deadlines, manual and scheduled reminders, audited overrides, historical evidence and CSV export. Reusable completion eligibility is available for Phase 7 attendance | Beta delivery hold and owner verification |
| 15. Gallery organization | Multiple seasonal and permanent collections, active-season defaults, presentation settings, permissions, destinations and submission states | Owner verification |
| 16. Gallery submissions | Slash command, message action, persistent forum buttons, live Realm Stories intake, multi-image previews, captions, attribution and duplicate detection | Beta activation and owner verification |
| 17. Gallery moderation | Automatic, staff review and trusted-role policies, contributor edits and removal requests, staff reports and history, audited archive and recovery, and managed publication queues | Beta activation and website delivery in Phase 6.5 |
| 18. Gallery browsing | Persistent panels, season and collection navigation, image stepping, search, sorting, full-resolution access and authorized website links | Owner verification |
| 19. Marker organization | Season and Realm association, editable categories and icons, multiple owners, screenshots and four visibility levels | Owner verification |
| 20. Marker submission and ownership | Guided submissions, typed questionnaires, duplicate proximity warning, owner editing, staff decisions and transfer, moderation history, archive and removal, and website publication intents | Beta activation and owner verification |
| 21. Marker directory | Persistent panels, active season default, season, Realm, dimension, category and owner filters, permitted answer search, nearby search, coordinate conversion and authorized map links | Owner verification and outbound synchronization in Phase 6.5 |
| 22. Website architecture | Central service with guild and feature approvals, explicit content selection and Beta destination and credential references | Owner verification |
| 23. Synchronization | Git batch publication, incremental changes, removal and restoration, ownership manifest, previews, persisted retry and history, and manual sync | Separate Beta destination and owner verification |
| 24. Website applications | Coastal-only Discord OAuth, shared forms and drafts, nonmember eligibility, secure submission, status and invitation API | HTTPS host, Beta OAuth registration and owner verification |
| 25. Website permissions | Platform authorization, suspension and revocation, plus community selection, activation, history and Sync Now controls | Owner verification |
| 26. Configuration | Editable per-setting Wizards and Manage Settings in the existing dashboard with persistent progress and activation controls | Owner verification |
| 27. Delivery | Combined release, cumulative schema 3 extensions and final integration checks | Owner acceptance |

The final integration adds per-form draft expiration, draft reminders, review
reminders and information-request reminders. Intervals default to zero and
existing activity without a recorded timestamp is excluded. Draft expiration
retains the application as historical evidence. Notifications require the
existing Beta application delivery authorization. Gallery purge erases image
payloads and contributor metadata after the 30-day recovery period and retains
the publication and deduplication identifiers needed for takedowns and replay
prevention.

### Core Beta migration verification

The protected recovery capture verified 212,825 rows before the migration.
Both cumulative migration passes completed with schema versions 1, 2 and 3.
The 77 Coastal applications and unpublished form version 11 matched their
pre-migration fingerprints. Core Beta retained four Gallery entries, four
Gallery publication records, 25 markers, 1,254 players and 553 Realm observations.
The Guide and acknowledgment tables held zero records both before and after
the migration. The rollback capture pairs the protected Beta environment
with the prior deployed revision `e2e2ae3`.

### Combined release owner acceptance

- **Applications** — complete a test draft, resume it, review it and check the
  stored status. Verify draft expiration and reminder controls before approving
  any delivery in a designated test flow.
- **Guides** — browse permanent and seasonal guides, verify scoped visibility,
  resume and record an acknowledgment, and check a form's guide requirement.
- **Galleries** — submit a test image twice, review the duplicate handling,
  archive and restore the original, and verify a managed publication intent.
- **Map Markers** — test a Realm-scoped marker and its questionnaire, owner
  permissions, moderation and private directory filtering.
- **Website Integration** — inspect approved public previews. Once the separate
  Beta infrastructure is ready, verify removal from a mocked or Beta site and
  complete a Coastal sign-in and submission.

### Operational activation holds

Keep automatic notifications, invitation creation and delivery, role writes,
historical replay, and production publishing inactive during Beta development.

Applications delivery defaults to held. A future activation requires a guild
in `PORTALBOT_BETA_APPLICATION_DELIVERY_GUILDS` and an enabled Applications
module. Review delivery defaults to the approved Beta test channel. A separately
approved test forum can be supplied as a Discord channel ID in the per-guild
`PORTALBOT_BETA_APPLICATION_REVIEW_CHANNELS` JSON map. Generated invitations
and persistent panel publication use the existing Beta test channel. A held
application can be explicitly sent by a community administrator from staff review
after activation. An interrupted invitation or review-post creation is recorded
as in progress for staff reconciliation because Discord may already have created it.

Phase 6.1 adds nullable workflow, availability and Realm routing fields while
preserving schema version 3 and its recorded checksum. The change does not
rewrite the 77 Coastal application records or publish recovered version 11.

### Guides owner verification

1. In Guides Setup, edit a permanent guide and prepare a guide for a planned season.
2. Publish the planned guide and verify member browsing exposes it when that season activates. Copy it to another season and confirm the copy starts with no acknowledgments.
3. Verify each visibility and acknowledgment mode, resume after reopening the guide, then publish updates with both carry-forward choices.
4. Filter the staff dashboard and export the CSV. Check that a reset changes current completion and retains the earlier evidence.
5. Use a test form to verify optional application and onboarding guide requirements.

Guide delivery is off by default. Approved test guilds can opt in through
`PORTALBOT_BETA_GUIDE_DELIVERY_GUILDS`. The Guides module must also be enabled,
and the guide must configure the action. Scheduled reminders use the saved
interval and optional audience roles. Seasonal reminders run for the active
season. Staff notifications use the approved Beta channel. Persistent Discord
panel posting uses the existing explicit confirmation and approved channel.
The guide implementation uses existing version and acknowledgment tables.

### Galleries owner verification

- Configure permanent and seasonal collections through Galleries Setup. Check the active-season default and verify staff can reopen a historical collection.
- Submit an image through the slash command and the message action. Verify duplicate rejection and role-based moderation.
- Check persistent caption buttons in an approved Beta forum and verify website queueing requires a submitter choice.
- Verify that a new eligible Realm Stories image appears once with the correct attribution, including after a bot restart.
- Archive and restore a test image. Verify moderation history and website queue state. The archive retains image bytes for 30 days and keeps the identity and digest after expiry.

Live Stories and Discord delivery use the opt-in environment variables
`PORTALBOT_BETA_GALLERY_STORIES_GUILDS` and `PORTALBOT_BETA_GALLERY_DISCORD_GUILDS`.
The first live poll for a configured Realm establishes the cutoff for new screenshots.
`PORTALBOT_BETA_GALLERY_DESTINATIONS` maps approved Beta guild IDs to explicitly
approved channels, forums and threads. The existing Beta test channel is also
available. The worker checks the saved publication reference after an interrupted
Discord post to avoid duplicate delivery. Website records queue pending publish
and removal actions for Phase 6.5. Additive fields retain schema version 3 and
existing images, publication records and historical seasons.

### Map Markers owner verification

- Configure two Realms for a test season. Verify the default shortcut and check
  that submitting or searching in one Realm does not return markers from another.
- Add required and optional category questions. Mark an answer as searchable and
  verify that unlisted answers and restricted markers are absent from search and
  authorized website previews.
- Create a marker with two owners, verify that both can edit it, then exercise
  staff approval, ownership transfer, archival and removal.
- Verify coordinates, screenshots, the directory panel and the link for each
  configured season, Realm and dimension.

Review notifications use the approved Beta test channel and the opt-in
`PORTALBOT_BETA_MARKER_REVIEW_GUILDS` setting. Marker publication records are
revisioned publish and removal intents for Phase 6.5. The marker payload retains
the existing coordinate and style fields used by the Coastal uNmINeD adapter.
Migrated prompts remain available in the Migrated questionnaire category.
Records with unverified season or Realm associations remain visible to marker
staff for review. They carry no inferred association. Schema version 3 remains
in place.

### Phase 6.5 Beta infrastructure

1. Create a separate Beta Git repository and pre-existing target branch with the
   Coastal site layout. Keep the production repository and production hostname
   separate. Keep each enabled gallery season in `site-src/seasons.json` with
   `hasGallery` enabled. The adapter uses that site's existing gallery manifest
   and asset locations. Preserve the Beta map's existing `custom.markers.js`
   source for each season, Realm and dimension. Guides have a separate generated
   index and page URLs under `guide/`.
2. Set `PORTALBOT_BETA_WEBSITE_DESTINATIONS` to a server-side JSON object keyed
   by an administrator-approved destination reference. Each value uses
   `url` for the exact Beta origin, `repo` for `owner/repository`, `branch` for
   the target branch, and `token_env` for the environment variable holding a
   repository-scoped GitHub credential with Contents read/write access. The
   variable name uses the `PORTALBOT_BETA_WEBSITE_TOKEN_` prefix.
   Use `marker_paths` to map `<season ID>:<Realm connection ID>:<dimension>`
   to the corresponding repository path ending in `custom.markers.js`.
   Keep the token in the PortalBot host's secret store.
3. In Website Integration, a platform administrator authorizes each feature
   for the chosen guild and reference. A community administrator selects the
   content and confirms feature activation. Set
   `PORTALBOT_BETA_WEBSITE_SYNC_GUILDS` to the comma-separated guild IDs
   explicitly approved for outbound synchronization. Verify a batch with
   Sync Now, then verify the files served from the Beta site. Sync history
   records the Git revision and retry state.
4. For Coastal applications, serve the Beta frontend and `/portalbot/*` under
   one HTTPS origin. Run PortalBot with access to the existing Beta database and
   Discord guild. Proxy `/portalbot/*` to PortalBot's loopback listener at
   `127.0.0.1:8786` with the path and query preserved. Set
   `PORTALBOT_BETA_OAUTH_PORT` to change that port. If the static Beta assets
   are built by GitHub Pages, serve them or proxy them behind the same HTTPS
   origin, with a separate route for the API. PortalBot needs outbound HTTPS
   access to Discord for OAuth and membership verification. Configure the
   reverse proxy to avoid logging OAuth callback query strings and strip cookies
   when forwarding static requests to a separate origin.
5. Create a separate Beta Discord OAuth application. Register exactly
   `https://<beta-host>/portalbot/oauth/callback` and use the `identify` scope.
   Set `PORTALBOT_BETA_OAUTH_ORIGIN` to `https://<beta-host>`,
   `PORTALBOT_BETA_OAUTH_CLIENT_ID` to the Beta Discord application ID, and
   `PORTALBOT_BETA_OAUTH_CLIENT_SECRET` to the secret from the host's secret
   store. Authorize and activate Applications for Coastal Craft only. Set
   `PORTALBOT_BETA_WEBSITE_APPLICATIONS=1` after the frontend and proxy are
   ready. The application feature uses the guild's normal Discord delivery
   and onboarding controls.

### Beta frontend contract

Serve the static application interface at `/apply/`. Send users to
`GET /portalbot/oauth/start` to sign in. Discord returns to the registered
callback, and the backend returns the browser to `/apply/`. The browser uses
same-origin requests and a secure HttpOnly session cookie. JSON responses are
non-cacheable. Sessions expire after an hour or when the bot restarts, and
drafts remain in PortalBot's database.

| Method and endpoint below `/portalbot/api/` | Contract |
| --- | --- |
| GET `session` | Returns verified Discord identity and a CSRF token for subsequent POST requests. |
| GET `forms` | Lists website-selected published forms with public question definitions and version IDs. |
| POST `start` | Accepts a numeric `version`. Returns the shared draft identifier as a string. |
| GET `draft?id=…` | Returns authorized draft answers, form, zero-based `wizard_page`, and `edit_revision`. |
| POST `progress` | Accepts string `id`, integer `revision`, `direction` from `back`, `skip`, `answer` or `submit`, and an answer `value` where applicable. For submit, send a UUID as `request_id` and reuse it on retry. |
| GET `applications` | Lists the signed-in user's Coastal Craft application statuses. |
| GET `invitation?id=…` | Returns the signed-in user's valid acceptance invitation when available. |
| POST `logout` | Accepts an empty JSON object and clears the session. |

Set `Content-Type: application/json` and `X-PortalBot-CSRF` on POST requests.
Render form content as text, retain application IDs as strings, and reload a
draft after a stale revision error. For conditional questions, use the saved
answers and the form's `when` rule when rendering the next visible question.
Information requests, staff decisions and responses continue through the
shared Discord application workflow.

### External requirements for Coastal Craft website applications

- A separately approved Beta website origin and test deployment destination.
- An HTTPS backend trusted to verify a Discord identity and call PortalBot's
  application service. The public browser must have no database access.
- A separate Discord OAuth application with the exact backend callback URL
  registered. The backend needs confidential credentials and server-side
  session storage.
- Beta-only service credentials configured outside the website and scoped to the
  test deployment. A separate repository or explicitly approved test destination
  is needed for live outbound publishing tests.
