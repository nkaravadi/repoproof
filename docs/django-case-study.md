# Django case study — full record

The headline result is in the [README](../README.md#results); this page is the full record behind it, including every limit of the run.

Rename `deconstruct()` — a method Django's migration system depends on — with no compatibility alias left behind.

- **Included:** 879 Django files + 1 test file we added (880 files) · read together in one [SubQ Savant](https://subq.ai) context — 1,629,353 tokens on the enumeration pass
- **Changed:** 135 verified places; plain code, not the model, checked each against the exact line
- **Workflow:** the ledger enumerated every exact occurrence, Savant decided each listed place, critique rounds checked the plan, the gate held until every place was decided, and the approved plan was applied — 156 rename sites decided, 155 verified and applied in 27 files, one withheld by a recorded operator decision
- **Result:** applied; **1,844 Django tests ran — OK** (18 skipped, 1 expected failure); compile check passed
- **What grep would do:** direct-call search found 62 lines; 78 of the 135 places were not direct calls. The grep-only version broke Django with an `AttributeError`. (A plain word search also does well here — `deconstruct` is a rare name.)
- **What refactoring tools can miss:** a name can hide in a string, a config file, or a mock; the program may build it while it runs or attach the method later. Django checks `hasattr(value, "deconstruct")`; its `@deconstructible` decorator gives the method to classes that never define it. We have not run a named IDE tool on this task.
- **The limits of this record:**
  - **135 is verified places changed, not a completeness total.** The tests are a chosen set; they judged the result and were not among the files read.
  - One verified fixture line was withheld by a recorded operator decision (keep): the line states the rename mapping itself, so the old name there is the subject of the sentence, not an API use.
  - A comment, `django/db/migrations/serializer.py:395` ("Anything that knows how to deconstruct itself"), is an English prose verb and was kept — as were the `deconstructible` decorator and the `django/utils/deconstruct.py` module name.
  - The added test file held the 20 extra cases (string-built names, `getattr`/`hasattr`, mocks, config, aliases) — separate from the 135. Our prompt and the file's labels pointed toward them, so they test the editing path, not unprompted discovery. (The 93 non-call places across all 156 decided rename sites include 15 in that file.)
  - In Pygments, RepoProof proposed 183 edits; the safety gate held and none were applied.
