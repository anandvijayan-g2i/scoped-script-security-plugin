The Jenkins Script Security plugin is checked out in `/app`. Maven and JDK 21 are installed, and the plugin's dependencies are already in the local Maven cache.

When a sandboxed Groovy script calls a method that isn't whitelisted, the call is rejected and the signature waits on the **In-process Script Approval** page (`/scriptApproval`) for an administrator. Today the only choice is all or nothing. Approving a signature lets every sandboxed script on the controller use it, so one team's need for one risky method opens it up for every team.

Administrators need to approve a signature for a narrower audience. They want to limit it to the jobs under certain folders, to people in certain groups, or to a window of time, and to combine these. They also need to see what they have granted, and later take it back or promote it to an ordinary global approval. Build this as **scoped approvals**, without changing how global approvals behave and without adding plugin dependencies or editing `pom.xml`.

Rules the feature must follow:

- A scoped approval names one signature and any mix of three optional qualifiers: folders, groups, and an expiry time. At least one qualifier must be given. A request with none, including one whose entries are all blank, is refused.
- A folder qualifier lists item full names such as `team-a` or `org/payments`. It covers the named item and everything beneath it, but nothing above it. A name must not match by plain string prefix, so `team-a` does not cover `team-ab`. Surrounding whitespace and leading or trailing `/` are ignored, and a path with an empty segment such as `a//b` is refused.
- The item a script belongs to is the item its sandbox was entered for. Failing that, it is the job whose build is running on the current executor thread. If no item can be determined, folder qualifiers never match.
- A group qualifier lists Jenkins group names. It is checked against the groups of the identity the script runs as at the moment of the call.
- Builds without a queue item authenticator run as SYSTEM. SYSTEM has no ordinary groups, not even `authenticated`. It satisfies a group qualifier only when the list explicitly contains `SYSTEM`, and listing `SYSTEM` gives nothing to real users.
- An expiry is a UTC instant. ISO-8601 with a `Z` or an offset is accepted, and a date-time without an offset (what a `datetime-local` input sends) is read as UTC. The approval stops working as soon as that instant is reached. This is checked on every call, so long-running jobs lose access on time. An expiry that is not in the future, or that can't be parsed, is refused. Expired approvals remain listed and are marked expired until an administrator removes them.
- **Matching inside one approval:** a list qualifier is satisfied when any one of its entries matches. A script in any of the listed folders satisfies the folder qualifier, and an identity in any of the listed groups satisfies the group qualifier. Every qualifier the approval sets must be satisfied for the approval to apply.
- **Matching across approvals:** one signature may have several scoped approvals, and a call is allowed if any one of them applies. A scoped approval covers only its own signature.
- A global approval of the same signature still allows the call everywhere, whatever scoped approvals exist.
- A call that no approval covers fails with the usual rejection, and the signature goes back to the pending list. That pending entry records the job and the user (not SYSTEM) behind the rejected call, even when the caller didn't supply them. Granting a scoped approval removes the signature from the pending list, as a global approval does.
- Signatures the plugin flags as dangerous may be scoped, but the UI keeps showing its dangerous warning. Signatures that can never be approved stay unapprovable.
- Revoking a scoped approval removes only that entry, and global approvals are untouched. Converting one replaces it with a global approval of its signature. Unknown IDs are reported as not found.
- The existing **Clear Approvals** action also removes all scoped approvals. **Clear only dangerous Approvals** also removes scoped approvals of dangerous signatures.
- Scoped approvals are saved with the rest of the script-approval data and come back with the same IDs when that data is reloaded. A `scriptApproval.xml` written before this feature loads unchanged.
- Only administrators can view or change scoped approvals. Changes require POST with a valid CSRF crumb.
- Installations that never create a scoped approval must not slow down. The per-call check must not grow with the number of jobs.

Interface, so the feature can be exercised from outside:

- `POST /scriptApproval/scopedApprove` with form fields `signature`, `folders`, `groups` (each comma- or newline-separated) and `expiresAt`. On success it returns 200 and JSON `{"id": "<approval id>"}`. Invalid input returns 400 with `{"error": "<message>"}`.
- `GET /scriptApproval/scopedApprovals` returns `{"approvals": [ ... ]}`. Each entry has `id`, `signature`, `folders`, `groups` (string arrays), `expiresAt` (ISO-8601 instant or null), `expired`, `dangerous`, `approvedBy` (user ID of the administrator) and `approvedAt`.
- `POST /scriptApproval/revokeScopedApproval` and `POST /scriptApproval/convertScopedApproval`, each with form field `id`. They return 200, or 404 for an unknown ID.
- On the `/scriptApproval` page, every pending signature gets an **Approve with scope** control. It opens a form whose inputs are named `folders`, `groups` and `expiresAt`. The page also lists every scoped approval with its signature, folders, groups, expiry and active/expired status, and gives each one **Revoke** and **Approve globally** buttons.

Add tests for what you build. Hidden tests use only the interface above, sandboxed scripts and builds, and `ScriptApproval` methods that already exist. The existing test suites must keep passing.
