# Security

Use [Report a vulnerability](https://github.com/devtonic0/devtonic-suite/security/advisories/new) for confidential reports. Do not publish an exploit or real user data in Issues. Include the commit, OS, affected feature, steps with dummy data and expected impact. If a key was exposed, revoke it at its provider first. Deleting a chat, file or commit is not revocation.

We maintain the current default branch. Earlier builds may not receive patches. Only install from the canonical repository, review dependencies and check changes before granting access to projects or accounts.

## Trust boundaries

Run as an unprivileged user. Open only repositories and profiles you trust. An agent that can use tools may read or change files and contact external services. The GUI is not a sandbox. Treat instructions inside files, websites and tool responses as untrusted. Check the selected directory, provider and model before sending a request. A local GUI does not mean local inference.

This preview embeds the agent in the same process as the GUI. Do not enter keys in the model, provider or prompt fields. Configure a separate test profile using the agent’s instructions. Closing the window is not a guarantee that a remote provider deletes the request. Do not share private transcripts or a real profile with maintainers.
