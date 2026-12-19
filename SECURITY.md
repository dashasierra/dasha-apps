# Security

An application in this catalogue runs its own code on the computer of whoever installs it. So the way in matters more than any one application:

- Every entry **pins** what is installed: a full commit hash, the SHA-256 of a file, or an exact PyPI version. A later change to the author's repository does not reach anyone until a reviewed pull request here changes the pin.
- Every change is reviewed by the owner before it is merged (see `.github/CODEOWNERS`).
- A bot opens pull requests for newer releases (`update-pins.yml`), but never merges one. Its job that handles fetched content has a read-only token, and the job that can write handles only fields checked against fixed patterns.
- The index is served over HTTPS from GitHub Pages. It is not signed, as the Python standard library cannot check a signature.

## Reporting a problem

If an application in the catalogue does something harmful, or you find a way around the pins, please report it privately, using **Report a vulnerability** on the Security tab of this repository, and not an issue. A harmful application is taken out of the catalogue at once. Applications already installed stay on the computers they were installed on, so the report says what to remove.
