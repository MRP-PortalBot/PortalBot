# Phase 6 development and Beta handoff

Phase 6 changes reuse the Core Beta schema and the existing guild-scoped configuration dashboard. The delivery is a partial implementation. Owner acceptance is pending.

## Available in Beta after module activation

| Module | Workflow |
| --- | --- |
| Applications | Private /apply, authorized Realm routes, cross-community /applications, persistent application panels, versioned form settings, private staff review, invitation retrieval and accepted-member onboarding. Outbound delivery remains subject to the Beta activation holds below. |
| Guides | Edit permanent and seasonal guides through Discord, preview and publish versions, browse nested sections, resume reading, and manage completion. The active season is resolved at browse time. |
| Galleries | /gallery submit and Submit to Gallery for the contributor's own attachments. Retains originals, generates thumbnails, deduplicates by digest, and queues submissions for private staff review. /gallery view browses approved entries. |
| Map Markers | /map submit stores private review submissions tied to the active season and default Realm. Staff may review and explicitly publish. /map view lists public dimension-scoped markers and /map mine lists the caller's private submissions. |
| Website Integration | Displays existing platform approvals and supports a read-only content preview for approved features. Website application eligibility is scoped to Coastal Craft. |

Use /configure to find the module, select Wizard, and enable it through the review screen. Existing settings, commands and records remain in place. The version 3 migration adds two form-key fields, a guild/form publication uniqueness index, and two draft progress fields to existing tables.

## Legacy evidence and infrastructure

The Coastal Craft Beta data contains an archived form with generic field labels, 77 existing applications, ten gallery collections, four gallery entries, six marker-question records and 25 markers. The Core snapshot has no Coastal guides or guide acknowledgments. Existing data stays intact and no historical content is replayed. The Captain’s Apps Script loads the live question labels and form text from its private content sheet. The read-only source sheet supplied the live headings, reference instructions, and all 15 prompts. A recovered version is stored as a reviewable Beta draft. Review routing and onboarding settings still require compatibility work before activation.

The public CoastalCraft/coastalcraft.github.io repository uses static GitHub Pages content and season-scoped gallery assets. Production and its deployed Apps Script are outside Beta. A separately authorized test site or repository, a trusted test backend with callback URL registered for a Beta Discord OAuth app, and securely configured test credentials are needed for end-to-end website work. No production credentials, deploys, requests or content are used.

## Open development items

- Coastal website authentication and application intake remain Phase 6.5.
- Guide synchronization to the website remains Phase 6.5. Guide completion is available as an eligibility check for future attendance work.
- Gallery collection management and moderation policies, Realm Stories and forum integrations, richer browsing and contributor workflows, synchronized removal and timed archive.
- Map questionnaire and category configuration, richer ownership and filters, nearby search, and map integration.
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
| 15. Gallery organization | Existing collections and active/default collection routing | Collection management, permissions, destinations and archive controls |
| 16. Gallery submissions | Slash and own-message submissions, multi-image validation and deduplication | Persistent forum submission and caption workflow, Realm Stories intake and destination selection |
| 17. Gallery moderation | Review queue and explicit publish/decline | Collection policies, ownership, reports, archive and recovery |
| 18. Gallery browsing | Search, sorting, season and collection filters and on-demand full-resolution browsing | Persistent panels, previous/next image navigation and authorized website links |
| 19. Marker organization | Active season and default Realm association for new markers | Historical selection, categories, icons and expanded visibility |
| 20. Marker submission and ownership | Coordinate entry, preview and staff decisions | Configurable questionnaires, multiple owners, edits, transfers and archives |
| 21. Marker directory | Public directory filters, coordinate display and conversion, and nearest-marker ordering | Multiple-owner filtering, permitted answer search, persistent panels and interactive map links |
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
