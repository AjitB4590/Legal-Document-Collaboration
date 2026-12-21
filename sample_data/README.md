# Documents and local submission requirements

**Start:** 18 December 2026  
**Deadline:** 23 December 2026, 11:00 AM IST  
**Submission form:** [Open submission form](https://docs.google.com/forms/d/e/1FAIpQLSdp-N51H3vVmPQ3J0nXVddPokwL_KmmKzcBMp57Bz9iShs_SQ/viewform)

Use the provided files for Mehta & Rao Legal (New Delhi) and Iyer & Menon Associates (Bengaluru). Build the five tasks in one collaborative application. Vaidh uses Next.js (React) with TypeScript for the frontend and Python with FastAPI for the backend. These are preferred; other suitable frameworks are allowed. Use a SQL database, MongoDB, or a combination. One database is enough; briefly explain your choices.

Mehta & Rao Legal represents two clients: Sahyadri Components (buying Kaveri Devices) and Aravali Research (a restricted dispute). Iyer & Menon Associates represents Malabar Trading (a supplier dispute). The law firms provide legal advice; the three clients receive it. Kaveri Devices is the company being bought.

These sample cases are fictional scenarios created for this assessment. The sample agreements are examples, not templates for legal use.

Dates inside the documents belong to the June–July 2027 case story. They are not assignment deadlines. Submit by 23 December 2026, 11:00 AM IST.

All five tasks are required in one working local prototype using the supplied cases and documents. Production readiness is not expected. Prioritize permissions, saved work, review and merge correctness, and clear design choices over visual polish. State unfinished features and limitations in your README.

## Load the starting cases

Use seed_data.json for the firms, clients, cases, users and access assignments. Include the local test-account usernames and passwords in your README. Exclude real account passwords, API keys and confidential client files. Provide a seed/reset command or repeatable setup procedure that restores the starting users, permissions and documents before each test scenario. Write a setup/import command; JSON IDs are labels, not a required database schema.

| Document | Exact filename | Case | Use |
| --- | --- | --- | --- |
| Sahyadri agreement — first draft | 01_acquisition_agreement_v1.docx | Sahyadri Components purchase case (A-ACQ-001) | Starting agreement: edit, comment, save versions and branch. |
| Sahyadri commercial terms | 02_commercial_terms.pdf | Sahyadri Components purchase case (A-ACQ-001) | Conflicting proposed dates and liability values. |
| Sahyadri English/Hindi client note | 03_bilingual_client_note.docx | Sahyadri Components purchase case (A-ACQ-001) | Client instructions and real formatting examples: headings, bold, italic, bullet/numbered lists, English/Hindi. |
| Sahyadri document review note | 04_due_diligence_note.pdf | Sahyadri Components purchase case (A-ACQ-001) | Missing/conflicting facts and source-linked findings. |
| Sahyadri requested amendments | 05_requested_amendments.docx | Sahyadri Components purchase case (A-ACQ-001) | Changes to prepare for partner review. |
| Sahyadri closing checklist | 06_closing_checklist.pdf | Sahyadri Components purchase case (A-ACQ-001) | Details to check and exact-version approval/export. |
| Sahyadri agreement — later draft | 07_acquisition_agreement_v2.docx | Sahyadri Components purchase case (A-ACQ-001) | Replacement source; check old citations and comments. |
| Aravali restricted dispute brief | 08_aravali_restricted_dispute.pdf | Aravali Research dispute (A-RESTRICTED-002) | Existing private document for same-firm access checks. |
| Malabar supplier agreement | 09_malabar_supplier_agreement.docx | Malabar Trading supplier dispute (B-MATTER-001) | Existing second-firm document for cross-firm access checks. |

Find the legal documents in sources/. Each is supplied in one format. source_manifest.json records its firm, case, source version, file hash and replacement relationship. Import the first Sahyadri agreement and its supporting files into the Sahyadri purchase case. Import the Aravali restricted dispute brief and Malabar supplier agreement into their own cases. Keep the later Sahyadri agreement for the source-replacement check.

Allowed reads: Maya opens the Aravali restricted dispute brief. Leena opens the Malabar supplier agreement.

Blocked reads: Nisha cannot open the Aravali restricted dispute brief. Maya, Arjun, Nisha and Kabir cannot open the Malabar supplier agreement. Leena cannot open any Sahyadri case document. Test each denial using the document’s ID, a preview link and search. Show these checks against imported documents, rather than empty cases.

At Mehta & Rao Legal, partner Maya Sen and lawyer/editor Arjun Rao can access the Sahyadri Components purchase case and Aravali Research dispute. Lawyer/editor Nisha Verma and invited lawyer/reviewer Kabir Das can access only the Sahyadri Components case. At Iyer & Menon Associates, partner Leena Shah can access only Malabar Trading’s supplier dispute. A partner is a senior lawyer. Only a partner with current case access may approve. Define and enforce branch/review/merge permissions on the server.

## AI demo mode

ai_cases.json describes normal, delayed, duplicate, cancelled, retried, failed and unauthorised rewrite replies. For the delayed-reply check, start a rewrite, edit and save the sentence while waiting, then deliver the earlier reply. It must not overwrite the newer text. Provide one rewrite action with a demo mode using prepared AI responses. This mode must work without a model download or API keys. Connecting a real model or AI API is optional.

Prepared replies simulate AI output only. Permission checks, version checks, request states, conflict handling and accept/reject logic must work in your app. Do not hardcode these behaviours for the supplied examples.

## Review table example (Task 02)

- Effective date: the date when the agreement starts to apply.
- Liability cap: the maximum amount the seller may have to pay under this agreement.
- Notice period: the number of days of advance notice required before ending the agreement.

To fill this table, you may write code that finds dates, amounts and notice periods in the document text. Alternatively, a demo AI service may return prepared example values. For example, it can return 15 June 2027 with a reference to clause 1 of the first Sahyadri agreement. No real model is needed for the demo.

Use the first Sahyadri agreement and Sahyadri commercial terms for this example, before importing the later Sahyadri agreement.

| Detail | Values found and their sources | Review status |
| --- | --- | --- |
| Effective date | First Sahyadri agreement, clause 1: 15 June 2027. Sahyadri commercial terms, Proposed effective date: 1 July 2027 (proposed). | Different values — needs review |
| Liability cap | First Sahyadri agreement, clause 2: INR 3,000,000. Sahyadri commercial terms, Proposed liability cap: INR 5,000,000 (proposed). | Different values — needs review |
| Notice period | The first Sahyadri agreement has no notice clause. Sahyadri commercial terms say no notice period has been agreed. | Unknown — do not show 0 days |

Let a lawyer enter a correction. For example, if the lawyer enters INR 4,000,000, label it as their correction and keep the original document values and source references visible. A correction is not partner approval.

For example, a date found in the first Sahyadri agreement must link to that draft’s effective-date sentence. Uploading the later Sahyadri agreement must not redirect the link to the new draft. Keep the original uploaded files unchanged. If the old file is archived, keep a link to it or label the finding “Older version”. If it cannot be opened, show “Source unavailable”. Use your own layout. The app must show values from the source versions being reviewed; the numbers above illustrate the expected behaviour.

### Word import/export: what must stay

Import the Sahyadri English/Hindi client note, make a small edit, export it as DOCX, and reopen it. Check that the text, headings, bullet/numbered lists, bold, italic and Hindi are preserved.

The exported file may use a different font, margins or page breaks. For example, a paragraph moving to the next page is acceptable; missing text or lost numbering is not.

## Make the application runnable on another computer

The README must list the supported OS/runtime versions, dependency-install commands, database configuration/migrations, starting-data command, seed/reset command or repeatable setup procedure, environment example, backend/interface launch commands, local URL or launch command, test logins and repeatable tests. Include required database configuration for all-or-nothing merges; choose and explain your own data model/atomicity method.

Test these steps from a fresh copy. A localhost link alone is not enough: the reviewer must install/run the app first. The local demo must not depend on your machine-specific paths, private accounts or paid API keys. Exclude installed dependencies, virtual environments, generated builds and real credentials from the source ZIP.

## Shared editing checks (Task 03)

A CRDT is a method used by collaboration libraries to combine edits from different users. It helps their copies reach the same result when changes arrive later or in a different order. You may use an existing library. Another option is to check document versions and ask users to resolve conflicts. Other methods are allowed. Choose a method you can explain and test.

Use Arjun and Nisha in separate browser profiles or different browsers on one computer. Keep them on the same document and branch. Maya may be a third user, editing a different clause. Automated tests that send requests as different users are also allowed.

| Situation | What to do | Why check this? |
| --- | --- | --- |
| Two people edit offline | Disconnect Arjun and Nisha. Have both change the same sentence. Reconnect them with different delays or arrival orders where your method allows. Keep both edits: combine safely or let users resolve the conflict. | Two lawyers may work from the same older copy. Keeping only the last change received could lose the other person’s work. |
| Lost “Saved” reply, retry and restart | Let the backend save an edit, but make the browser miss the “Saved” reply. You may simulate this in a test. Send the same edit again, then restart the backend. The edit and its saved revision must appear once. | A lost reply does not mean the save failed. Sending the edit again must not duplicate it, and a restart must not erase saved work. |
| Access removed while offline | Take Nisha offline and type an edit. As Maya, remove her case access. Reconnect Nisha. Block new reads, edits and live updates, and show that her pending edit was not saved. | A person removed from a case must not regain access through an old login or send pending changes after their access has been removed. |

Measure one example of the time between an edit and the other user seeing it. Record the time and how you measured it in the README. Explain any delay/order test that cannot occur in your chosen design.

Optional CRDT reading: https://docs.yjs.dev/

## Saved drafts, merging and approval (Task 04)

### Keep saved versions unchanged

An earlier saved version must never change when somebody edits a newer draft. This is what “immutable” means here.

Example: draft 1 (INR 3,000,000) → draft 2 (INR 4,000,000) → draft 3 (restore draft 1’s text). Drafts 1 and 2 remain unchanged.

Record who saved each version, a change note and the earlier version it continues from. A merged version records both input drafts. Restoring old text creates a new version after the current one.

### Compare three copies

For this example, both branches start from the same saved draft. Compare three copies: that starting draft, Arjun’s edited draft and Nisha’s edited draft. These proposed edits still need partner approval. The table illustrates decisions; the app combines the actual document text.

| Clause | Starting copy | Arjun’s draft | Nisha’s draft | What to do |
| --- | --- | --- | --- | --- |
| Effective date | 15 June 2027 | 1 July 2027 | 15 June 2027 (unchanged) | Keep Arjun’s new date. |
| Notice period | Not included | Not included (unchanged) | 30 days (proposed) | Keep Nisha’s proposed notice clause. |
| Liability cap | INR 3,000,000 | INR 4,000,000 | INR 5,000,000 | Conflict: show both values for a lawyer to resolve. |

The date change and notice addition affect different clauses, so both can be kept. The liability amounts clash. Keep both proposals until a lawyer resolves the conflict, records the reason and retains any open comments.

For later merges, find the shared starting version again from the saved history. It may be newer than the first draft. If there is no clear starting version, stop and explain.

### Approval covers the reviewed version

1. Prepare a merge preview and resolve any conflicts.
2. Obtain Maya’s approval.
3. Change one branch before merging.
4. Show that the old approval is rejected.
5. Generate a fresh preview and resolve any conflicts.
6. Obtain fresh approval and merge.

Suppose Maya approves the combined draft in the preview. Record which saved version of Arjun’s branch, which version of Nisha’s branch, and which combined text she approved.

If either branch gets a new version, or the combined wording changes, the earlier approval must not allow the new result to merge. Show an updated preview and ask for approval again. Keep the earlier approval in history.

Optional merge background: https://git-scm.com/book/en/v2/Git-Branching-Basic-Branching-and-Merging

## Video and handwritten answers

Record one short 3–4 minute video. Briefly show permissions, editing/comments/sources, shared editing, branches/review/merging and AI suggestions. Explain your main choices, show one problem and how the app handles it, and mention unfinished work.

Work through the brainstorming questions on each task page as you design and test the application. Be ready to explain choices using your own code and tests.

Answer the ten scenario questions on the submission page by hand, keeping each answer to 2–4 lines. For implemented work, name a relevant function, data record or test. State unfinished parts honestly. Small sketches are welcome. Scan the numbered answers into one PDF. The task-page brainstorming questions do not need separate written answers.

## Submit

Submit by **23 December 2026, 11:00 AM IST** using the [assignment submission form](https://docs.google.com/forms/d/e/1FAIpQLSdp-N51H3vVmPQ3J0nXVddPokwL_KmmKzcBMp57Bz9iShs_SQ/viewform).

Required fields: full name, the email used for your internship application, the code-ZIP download link, video link, scanned-answers PDF link, and the declaration.

Optional fields: GitHub repository, up to two paid/unpaid internship proof links, and brief internship/contribution details. Leave the internship fields blank if not applicable.

Upload the ZIP and scanned PDF to Google Drive or another file host, then paste their links into the form. Check that all three submission links open for reviewers without requesting access. Hosting the app is optional.

Include a README with install/database/startup commands, starting data, test accounts and test instructions. The application must run locally without your personal accounts or paid API keys.

**To keep the assessment fair, individual technical guidance and solution hints will not be provided. Make reasonable assumptions and note them in your README. You may report problems opening files or using the submission form. Complete the assignment to the best of your ability.**

Shortlisted candidates will demonstrate the app, explain their choices and make a small change during the interview. Clearly state anything unfinished, reused libraries and significant AI assistance. All five tasks remain expected.

Each task begins with a yellow scenario explaining the everyday legal situation, what can go wrong and how the application helps. The scenarios explain the purpose; the build points define the requirements.
