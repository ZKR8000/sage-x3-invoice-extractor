# 7. Offline by default, honest about it

Status: accepted

## Decision

The tests, the demo and the CI run without an API key: a replay reader answers from recordings named after the file's SHA-256. The recordings of the evaluation set are written by the dataset generator from the ground truth (with the misreadings each case needs). They are stand-ins for the model, not its answers.

So the replay run measures the decision logic end to end (24/24 cases, zero unsafe sends), not the model's reading accuracy. The same command with `--reader claude` and an API key measures the model on the same documents: field accuracy, decisions, cost and time.

## Consequences

Anyone can clone and run the project for free. No figure of model accuracy is published until it has been measured with the real API.
