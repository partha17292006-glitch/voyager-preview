# Voyager engineering principles

Keep each workflow as simple as the problem allows. Design for the traveler's intent across different phrasings, languages, misspellings, and follow-up turns.

- Use the existing supervisor to extract structured meaning from free text. Avoid growing lists of sentence patterns or adding a separate model call for each feature.
- Put calculations, business rules and validation in small, shared Python functions. Keep deterministic shortcuts narrow and test them against similar expressions with different meanings.
- When a required detail is ambiguous, preserve confirmed facts, ask a focused question and wait before calling travel providers.
- Add regression tests for the reported example, paraphrases, boundaries and failure cases. Explain assumptions and supported limits honestly.

## Voyager 3.0 collaboration

- Build and maintain the supervisor, storage, UI, tracing, tests and integration independently. Keep the existing planner operational during migration.
- The developer contributes product and behavior decisions. The assistant implements the agreed tools, including selection, filtering, duplicate handling, integration and tests. Discuss significant design changes before expanding the product. Synthetic test tools must stay out of the production registry.
- Let the supervisor choose capabilities dynamically. Keep provider evidence, validation, arithmetic, session isolation and resource limits in code. Record architectural decisions and progress in Markdown.
