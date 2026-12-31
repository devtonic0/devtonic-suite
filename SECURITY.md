# Security

Use [Report a vulnerability](https://github.com/devtonic0/devtonic-suite/security/advisories/new) for confidential reports. Do not publish an exploit or real user data in Issues. Include the commit, OS, affected feature, steps with dummy data and expected impact. If a key was exposed, revoke it at its provider first. Deleting a chat, file or commit is not revocation.

We maintain the current default branch. Earlier builds may not receive patches. Only install from the canonical repository, review dependencies and check changes before granting access to projects or accounts.

## Trust boundaries

Run as an unprivileged user. Open only repositories and profiles you trust. An agent that can use tools may read or change files and contact external services. The GUI is not a sandbox. Treat instructions inside files, websites and tool responses as untrusted. Check the selected directory, provider and model before sending a request. A local GUI does not mean local inference.

Foreground chat embeds the agent in the GUI process. An explicitly approved worker chain embeds it in a separate Suite process that can outlive the window. The launch authorizes sharing non-private project files with the selected model for the chain. Stop it in Workers, not by closing Chat. Stage titles, reported task lists and public reports are retained in the local profile. Do not enter keys in the model, provider or prompt fields. Configure a separate test profile using the agent’s instructions. Closing the window is not a guarantee that a remote provider deletes the request. Do not share private transcripts or a real profile with maintainers.

Project access defaults to automatic non-private file reads, text edits, selected inspections and checked output sharing, including authorized phone work. Filtering is heuristic. Use **Chat only** to disable tools, or **Config → Agent → Review routine tools** for stricter review. Saved rules and Full access still apply in project chats.

**Scan project** is local. It does not run project scripts or send files to a provider. Check the preview before saving: project text can be inaccurate, private or misleading. In desktop project chats the model can read and update saved tasks and Mission phases under the same read and edit permissions. Removing a row through these tools requires confirmation each time, even with Full access. Keep sensitive information out of the tracker. The tracker tools exclude Notes and unknown config fields.

Only approve saved queues from trusted projects. Launch authorizes the queue selector; selectors, tests and gates are project code running as your OS user. Full gates need a separate desktop decision even under Full access. A disposable devnet copy prevents accidental reuse of local data, not deliberate access to other paths, shared vendor files, system services or the network. Suite checks selector output but cannot certify it or constrain the side effects of an approved command. Saved permissions, Full access and restoring a workspace never authorize a launch on their own.

Only enable **Allow project work** on a trusted phone and companion host. A device with this grant can submit project work and launch paid workers without another desktop launch decision. Workers can read project files. Saved permissions and Full access in the target window apply. **Share open workspaces** extends the phone’s capabilities to all open saved windows in that profile, including windows opened later. The desktop trusts processes running under the same OS user. To revoke a lost phone, unlink it in the original desktop window. Stop already admitted work separately.
