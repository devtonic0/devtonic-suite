# Gmail and Google Calendar

Open **Gmail** or **Calendar** in Suite. Both tabs use the same Google account in the current Suite profile, not an account from Devtonic Desktop, Chat, the command line or another profile.

## Connect an account

1. In Google Cloud Console, create or select a project you control. Under **APIs & Services → Library**, enable **Gmail API** and **Google Calendar API**.
2. In **Google Auth Platform**, set up the consent screen and audience. If the app is external and in testing, add your Google email under **Audience → Test users**. Under **Data Access**, allow Gmail read-only access, sending email and managing events on calendars you own.
3. Under **Clients → Create client**, select **Desktop app**. Download the JSON file. Keep it outside projects, source control and shared folders. Do not paste it into Suite or Chat.
4. In either tab, choose **Choose file & sign in** and select that download in the native file picker. Use only your own trusted client. Sign in and approve all permissions in the system browser on this computer. Return to Suite after approval. No copying a browser address or a code is required.

If sign-in fails, check the project, application type, API permissions and test users. Your organization may block third-party apps. The browser must be able to return to this computer's loopback interface. **Cancel sign-in** stops waiting; sign-in also times out after three minutes. A testing app may require signing in again after a week. If access expires, disconnect, then connect again.

## Use the tabs

- **Gmail** starts with the 15 newest inbox messages. Search with Gmail operators such as `is:unread`, `from:` or `older_than:7d`. Narrow the search for older results. Open a message to read its text without changing its read status. HTML-only messages are converted to text. No links, images or attachments are opened. Large messages may not fit.
- **Compose** accepts up to ten plain addresses separated by commas. **Review & send** shows the sending account, recipients, subject and complete plain-text message in Suite’s review panel. Only approval sends it.
- **Calendar** shows up to 60 events on the primary calendar. **Upcoming** starts now; **Today** or a selected date starts at local midnight. Pick a range and open an event for details. Times are local to this computer. All-day dates are calendar days, not instants at midnight.
- **New event** creates an event without guests. Use local times, avoiding skipped or repeated times at clock changes. For an all-day event, choose the first and **last included** days. **Review & create** shows the exact times with offsets or the date range and Google's exclusive end date. Only approval adds the event.

Declining leaves your draft in the tab. Drafts are not saved to disk. Suite does not automatically resend a message or recreate an event after an error. If the outcome is uncertain, check **Sent** or your calendar before deciding whether to submit again. Reload to check for account changes. If the account changed, copy any draft you need before discarding it; it cannot be submitted from the new account.

## Privacy and disconnect

Only the native host contacts Google. Sign-in opens the system browser and uses a temporary loopback listener. The offline panels get the connected email, a local revision and requested message or event fields. They do not receive sign-in credentials. Suite does not automatically send this data to Chat or an agent.

Suite keeps the offline sign-in and desktop client details in `google-workspace.json` under the current private Suite profile. Treat this as sensitive: on Linux and macOS it is an owner-only file, not encrypted by Suite; on Windows the contents are protected for the signed-in Windows user. Short-lived access is kept in native memory. Protect your operating-system account and backups.

**Disconnect** asks before removing the local sign-in for both tabs in this profile, including other windows using it. It does not delete the original download, sign out your browser or revoke permissions at Google. For revocation, remove the app under your Google Account's third-party connections. Reconnect separately for another Suite profile.
