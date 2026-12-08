# Phase 6 development and Beta handoff

Phase 6 changes reuse the Core Beta schema and the existing guild-scoped configuration dashboard. The delivery is a partial implementation. Owner acceptance is pending.

## Available in Beta after module activation

| Module | Workflow |
| --- | --- |
| Applications | Private /apply, authorized Realm routes, cross-community /applications, persistent application panels, versioned form settings, private staff review, invitation retrieval and accepted-member onboarding. Outbound delivery remains subject to the Beta activation holds below. |
| Guides | Edit permanent and seasonal guides through Discord, preview and publish versions, browse nested sections, resume reading, and manage completion. The active season is resolved at browse time. |
| Galleries | Seasonal and permanent collections, Discord upload and context submissions, persistent forum and browsing buttons, live Realm Stories intake, moderation and 30-day recovery. Gallery browsing supports search, filters, sorting and full-resolution access. |
| Map Markers | Seasonal, Realm-scoped marker submissions with category questionnaires, ownership and visibility, staff moderation, and an interactive directory. Marker changes can queue approved website publication intents. |
| Website Integration | Displays existing platform approvals and supports a read-only content preview for approved features. Website application eligibility is scoped to Coastal Craft. |

Use /configure to find the module, select Wizard, and enable it through the review screen. Existing settings, commands and records remain in place. The version 3 migration adds two form-key fields, a guild/form publication uniqueness index, and two draft progress fields to existing tables.

## Legacy evidence and infrastructure

The Coastal Craft Beta data contains an archived form with generic field labels, 77 existing applications, ten gallery collections, four gallery entries, six marker-question records and 25 markers. The Core snapshot has no Coastal guides or guide acknowledgments. Existing data stays intact and no historical content is replayed. The Captain’s Apps Script loads the live question labels and form text from its private content sheet. The read-only source sheet supplied the live headings, reference instructions, and all 15 prompts. A recovered version is stored as a reviewable Beta draft. Review routing and onboarding settings still require compatibility work before activation.

The public CoastalCraft/coastalcraft.github.io repository uses static GitHub Pages content and season-scoped gallery assets. Production and its deployed Apps Script are outside Beta. A separately authorized test site or repository, a trusted test backend with callback URL registered for a Beta Discord OAuth app, and securely configured test credentials are needed for end-to-end website work. No production credentials, deploys, requests or content are used.

## Open development items

- Coastal website authentication and application intake remain Phase 6.5.
- Guide synchronization to the website remains Phase 6.5. Guide completion is available as an eligibility check for future attendance work.
- Outbound gallery website synchronization remains Phase 6.5.
- Outbound marker synchronization to website maps remains Phase 6.5.
- Website outbound synchronization, history, retries, and backend integration. Module setup needs additional settings coverage.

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
| 22. Website architecture | Centralized guild-scoped approvals and public-content previews | Live integration and per-feature publication policy |
| 23. Synchronization | Downloadable preview | Outbound publishing, batching, retries, history, removals and manual sync |
| 24. Website applications | Coastal-only authorization boundary | Shared application intake, OAuth, trusted backend and website workflow |
| 25. Website permissions | Platform approval checks and guild-scoped preview | Full platform connection management and community publication controls |
| 26. Configuration | Existing dashboard, progress and activation framework | Complete per-setting wizards and editable Manage Settings for all five modules |
| 27. Delivery | Intermediate Beta deployment at e2e2ae3 | Focused verification of remaining work, full Phase 6 Beta deployment and owner acceptance |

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
