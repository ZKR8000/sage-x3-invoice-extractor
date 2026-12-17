# 4. Nothing goes to the hub on its own unless every check passed

Status: accepted

## Decision

Three outcomes: `send` when there is no issue at all, `reject` when the document is not one invoice, `review` for anything else. There is no confidence score and no threshold to tune: any issue means a person looks at it.

A person who corrects a reading takes responsibility for it: the reading issues are cleared, the business checks run again on the corrected invoice, and the invoice can only be approved when they all pass and the UBL can be built. Credit notes go to a person until the hub handles them.

Corrections use optimistic locking (a version number), so two people cannot overwrite each other.

## Consequences

An invoice entered wrongly costs more than a minute of review: the evaluation counts "unsafe sends" (sent alone but should have gone to a person) and that number must stay at zero.
