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

## Approved decision coverage

| Decision | Implemented | Remaining development |
| --- | --- | --- |
| 1. Universal applications | Guild-scoped versioned forms and a resumable wizard | Full form configuration and branded entry points |
| 2. Application entry methods | Community slash command | Persistent entry panels, MRP routing and Coastal website entry |
| 3. Destination membership | Membership policy, verified-account option and role eligibility | Destination membership resolution for remote callers |
| 4. Acceptance and onboarding | Staff decision is persisted | Invitations, delivery, pending onboarding and role assignment |
| 5. MRP community connections | Existing Realm infrastructure | Connection approval, exposed form authorization, routing and disconnection |
| 6. Review destinations | Private staff command and protected status transitions | Channel and forum routing, per-form reviewer roles, assignments, private notes and full decision history |
| 7. Form builder | Validated JSON import, typed answers and conditional questions | Interactive builder, branding and scoped profile autofill |
| 8. Applicant dashboard | Same-guild status, resume, withdraw and information replies | Cross-community history, notifications and invitation retrieval |
| 9. Application automation | Manual review | Configurable automation, delivery state and staff fallback |
| 10. Templates and migration | Starter templates and recovered Coastal draft | Template sharing and import/export workflow |
| 11. Community guides | Guild-scoped drafting, publishing and reading | Persistent panels, selected-role access and integration into applications and onboarding |
| 12. Seasonal and permanent guides | Versioned pages with nested section paths | Explicit season association, copy-forward, richer page content and content editing |
| 13. Acknowledgment | Reference, whole guide, section and required page modes with version-specific records | Resume interface, carry-forward controls and completion actions |
| 14. Completion management | Staff CSV export of completed acknowledgments | Dashboards, filters, deadlines, reminders, overrides and attendance eligibility integration |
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
