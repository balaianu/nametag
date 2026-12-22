# Security

The collection is private material by nature: notes about real people, relationship stances, hearsay chains. Treat the database file accordingly.

## Reporting

Please report vulnerabilities privately through GitHub's private vulnerability reporting on this repository, or by contacting the author through the repository profile. Do not open public issues for security-sensitive reports.

## The threat model in one paragraph

Names and notes are text other people influenced, and the identity injection renders them inside an agent's instructions. Write-time validation strips control characters; quotation marks are stored as given and stripped at render, where the census renders remaining names inside quotation marks under a data-not-instructions label, and strangers never render by name at all. These measures narrow the injection surface; they do not eliminate it — the model reading the context is the last line of defense. The database is unencrypted SQLite: its protection is owner-only permissions and the operating system's account boundary, not cryptography.
