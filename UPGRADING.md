# Upgrading the live portal without losing data or logins

For whoever deploys a new version to the SRCF (www.cambridgematuresoc.com,
also mss.soc.srcf.net). Read the whole page once before starting; the
actual work is about fifteen minutes.

The live portal is the folder `/public/societies/mss/mature-student-society`
(the one with `run_on_srcf.sh` in it), started by `run_on_srcf.sh` on
webserver.srcf.net. Apache serves `/static/` straight from
`/public/societies/mss/public_html/static`; the portal copies the current
stylesheets, scripts and fonts there every time it starts.

## Portal reliability and member plans update

Apply the new notifications migration with the normal upgrade steps, and add
`process_notifications --quiet` every five minutes alongside `process_formals`
and `close_polls` (exact cron lines are in DEPLOYMENT_SRCF.md, section 11).
Notification emails now wait safely in the database until this worker runs.
Admin → Health checks both email workers and reports stuck or failed messages.

Before release, run event, poll, survey and formal concurrency tests against an isolated
database using the live database engine; SQLite skips row-lock checks. The
changes protect last places, waitlists, volunteer slots, final poll outcomes and
survey responses submitted while an organiser changes or closes the survey.
The member dashboard includes formal plans. Members can include available
formals in the calendar using a filter that starts switched off. Draft messages
and invalid forms keep their contents so members can correct them.

## What lives where (and what must survive an upgrade)

| Thing | Where it is | Touched by an upgrade? |
|---|---|---|
| Members, events, RSVPs, polls, pages, sessions (who is logged in) | The society **MySQL database** (`mss` on host `mysql`) | No. Code files and the database are separate. `migrate` only *adds* tables and columns. |
| Secrets and settings (`DJANGO_SECRET_KEY`, database password, `RAVEN_MODE=header`, `DJANGO_DEBUG=false`) | `.env` in the portal folder | **Must be kept.** Never overwrite or regenerate. |
| Member photos, event pictures and pictures for the pages | `media/` in the portal folder | **Must be kept.** Not in the repository. |
| Raven login | Apache `.htaccess` files under `public_html` | Not part of the code. Leave alone. |
| The code | The portal folder (everything else) | Replaced. |

Three rules that protect the live site:

1. **Never run `seed_demo` without `--categories-only` on the live site.** It
   creates demo members, events and messages. `run_on_srcf.sh` seeds
   nothing; a brand-new install runs `seed_demo --categories-only` once.
2. **Never change `DJANGO_SECRET_KEY` as part of an upgrade.** Sessions are
   signed with it; a new key logs every member out and invalidates the
   set-password links in any unanswered invite emails. (Rotate it only on
   purpose, after a leak, and tell members.)
3. **Never delete the portal folder to "start clean".** `.env` and `media/`
   live inside it. Copy new files over the old ones, or use `git pull`.

Logins survive an upgrade because nothing about them is in the code:
Raven members are identified by Apache and matched to their account in the
database; associates' passwords are in the database; both kinds of session
are rows in the database. Keep the database and `.env`, and everyone stays
logged in.

## Before you start: take a backup

In PuTTY on `shell.srcf.net` (replace `<password>` with the MySQL password
from the SRCF control panel email; the command asks for it if you leave `-p`
bare):

```bash
mkdir -p /societies/mss/backups
mysqldump -h mysql -u mss -p mss | gzip > /societies/mss/backups/mss-$(date +%F).sql.gz
ls -la /societies/mss/backups/
```

That file is the whole database. If anything goes wrong, restoring it is one
command (see "If something goes wrong" below). Also copy `.env` somewhere
safe: `cp /public/societies/mss/mature-student-society/.env /societies/mss/backups/env-$(date +%F)`
(private space, so other SRCF users can't read the copy).

## Step by step

All of this happens on **webserver.srcf.net** (PuTTY), in the portal folder
`/public/societies/mss/mature-student-society`.

**1. Put the new code in place.** Either way, `.env` and `media/` are left
alone.

- *With git on the server:*
  ```bash
  cd /public/societies/mss/mature-student-society
  git fetch origin
  git checkout feature/admin-ux-and-content && git pull   # or: git pull origin main, once merged
  ```
- *With WinSCP:* download the branch as a ZIP from GitHub (Code → Download
  ZIP), unzip it on your PC, and drag the **contents** of the unzipped folder
  into the portal folder, choosing "overwrite" when asked. Do **not** delete
  the folder first.

**2. Install dependencies and check the settings.** In PuTTY:

```bash
cd /public/societies/mss/mature-student-society
set -a; . ./.env; set +a
.venv/bin/pip install -r requirements-srcf.txt
.venv/bin/python manage.py check          # must say "no issues"
```

Don't run `migrate` here: the old code is still serving, and it can't write
to tables that already have this release's new columns. The restart in
step 3 stops the old code, then applies the migrations and copies the new
static files before starting the new code.

**3. Restart the portal.** First see which account runs it:

```bash
ps -eo user,args | grep [g]unicorn        # the first column is the account
```

- Run by **mss** (a society service, the usual case): find the unit and restart it
  ```bash
  sudo -Hu mss XDG_RUNTIME_DIR=/run/user/$(id -u mss) systemctl --user list-units --all | grep -i -E 'mss|portal'
  sudo -Hu mss XDG_RUNTIME_DIR=/run/user/$(id -u mss) systemctl --user restart <unit>
  ```
- Run by **your own account**: `systemctl --user list-units | grep -i -E 'mss|portal'`,
  then `systemctl --user restart <unit>`.

Always **restart**, never "reload": a reload skips `run_on_srcf.sh`, so
migrations and static files wouldn't be applied.

**4. Check the site.** Open https://www.cambridgematuresoc.com/ logged out,
then log in with Raven and open /me/ and /admin/. Open **Admin → Overview →
Site health** and press **Run all checks**: the banner at the top says
whether anything is broken, and every red or amber row says what to do and
who should do it. If the site shows "Service Unavailable", see "If
something goes wrong" below.

## One-time setup (October 2026 release)

Do these once, in order, between steps 2 and 3.

1. **Check nothing private is open to other SRCF users.** Everything under
   `/public/societies/mss/` can be read by any SRCF user.
   ```bash
   cd /public/societies/mss/mature-student-society
   stat -c '%A %U:%G %n' .env media
   ```
   The last three characters of each mode are what *other* users may do;
   they must be `---`. Each fix is run by the owner (the `%U` column):
   - `.env`: `chgrp mss .env && chmod 660 .env`, or when mss owns it,
     `sudo -u mss sh -c 'chgrp mss .env && chmod 660 .env'` (`sudo` in
     front of the first command alone wouldn't cover the second). The
     society's admins can still read and edit it. If it was readable by others, also change the
     MySQL password (control.srcf.net) and `DJANGO_SECRET_KEY` (this logs
     everyone out; tell members), because the SRCF's snapshots keep old
     copies of the file.
   - `media`: `chmod o-rwx media` (with `sudo -u mss` in front when mss
     owns it).

   The portal's socket closes itself to other users from this release on
   (`gunicorn.conf.py`); after the restart, `stat -c '%A %G' sockets/web.sock`
   should show `srwxrwx--- mss`.
2. **Tell the portal where Apache serves `/static/` from, and the site's own
   address.** (Without the first line, a live portal now uses
   `public_html/static` beside its own folder, which is where Apache serves
   it on the SRCF; set it if Apache serves another folder.) In
   control.srcf.net, check whether cambridgematuresoc.com has
   its own "Document root"; if it does, use that folder's `static` below.
   Add the two lines on the server (a Windows editor can add invisible
   characters that break `.env`):
   ```bash
   printf '\nDJANGO_STATIC_ROOT=/public/societies/mss/public_html/static\nDJANGO_SITE_URL=https://www.cambridgematuresoc.com\n' >> .env
   grep -c '^DJANGO_STATIC_ROOT=' .env        # must print 1
   ```
3. **Let the portal keep that folder current.** Whoever owns it (`stat -c %U /public/societies/mss/public_html/static`)
   runs `srcf-soc-permfix mss`, so the account that runs the portal can
   replace the files there.
4. Restart (step 3 above) and press **Run all checks** on Admin → Health. If “The site's look is ready on the server” is amber, run
   `set -a; . ./.env; set +a; .venv/bin/python manage.py sync_static` and restart again.
5. **Schedule the daily health check** on sinkhole (`crontab -e`, next to
   the `close_polls` line below). Cron mails its owner only when something
   needs attention, and the run also tidies old records:
   ```
   30 7 * * * cd /public/societies/mss/mature-student-society && set -a && . ./.env && set +a && .venv/bin/python manage.py health_check --trigger cron --quiet --prune
   ```
6. **Back the database up every night** (strongly advised: the SRCF's own
   snapshots are best-effort). Keep the MySQL password where only you can
   read it, then add the dump to the same crontab:
   ```bash
   ( umask 077 && printf '[client]\nhost=mysql\nuser=mss\npassword=%s\n' '<password>' > /societies/mss/.my.cnf )
   ```
   ```
   15 3 * * * bash -o pipefail -c 'mysqldump --defaults-extra-file=/societies/mss/.my.cnf mss | gzip > /societies/mss/backups/.db.part && mv /societies/mss/backups/.db.part /societies/mss/backups/db-$(date +\%u).sql.gz'
   ```
   That keeps seven files, one per weekday, and a dump that fails leaves
   the last good file in place rather than an empty one (cron mails you
   mysqldump's error). Then tell the portal where they go, so Site health
   checks that a fresh one arrives every night:
   `printf '\nMSS_BACKUP_DIR=/societies/mss/backups\n' >> .env` and restart.
7. **Ask an outside monitor to watch the site** (free, five minutes): at
   uptimerobot.com, add a *keyword* monitor for
   `https://www.cambridgematuresoc.com/healthz` that expects the word `ok`,
   alerting the webmaster and the committee address. Site health shows it
   working within the hour.

## After this release: three settings and one cron line

- **Site health** (Admin → Health) checks 23 things in
  eight groups: whether the site answers and how fast, whether visitors get
  this version's stylesheets, whether a Raven login can be faked, the
  certificate, private files, email, scheduled jobs, backups, the database,
  storage and the society's own setup. Each row says what to do and who
  should do it; super admins also see the technical detail. Most checks run
  whenever the page opens. **Run all checks** adds the ones that fetch the
  site over the internet or look through files on the server, which takes up
  to 20 seconds. A red mark on the Overview tab means something is broken
  (super admins see amber too), the dashboard has a one-line summary, and a
  30-day strip shows how each day went. Server errors are now recorded, by
  where in the code they happen (never the page's address, nor anything a
  member typed), and visitors get a friendly page instead of "Server Error
  (500)". `/healthz` answers `ok` for an outside monitor, and
  `manage.py health_check` gives the same report on the server (exit status
  0, 1 or 2). New tables: the restart's `migrate` adds them. Optional
  settings in `.env`: `MSS_BACKUP_DIR` (see one-time step 6),
  `MSS_QUOTA_MB` (the society's disk quota, for the storage gauge) and
  `MSS_PUBLIC_HTML` (only if Apache's web folder isn't the one holding
  `DJANGO_STATIC_ROOT`).
- **The society's addresses.** The mailing list is `mss-members@srcf.net`
  (a Mailman 2.1 list; its admin pages are at
  https://lists.srcf.net/mailman/admin/mss-members, behind the SRCF login
  and then the list's own admin password, which the SRCF emailed to
  mss-admins when the list was made and which the control panel can reset).
  `mss-admins@srcf.net` reaches every admin of the mss account and owns the
  list. The Mailer's "One address" now starts on the list (a migration
  fills it in), and the site sends from `MSS <mss-admins@srcf.net>` unless
  `.env` names another sender.
- **Download the website's mailing addresses.** Admin → Mailer gives
  everyone the website mails, for an audience (website members, the old
  list, or both, each inbox once; opted-out, banned and unsubscribed people
  are left out), as a spreadsheet with names or as addresses only, one per
  line. A fifth choice, "People who stopped the mailer", lists those who
  opted out, were banned or unsubscribed. Every download is recorded in the
  audit log, and so is a download of the old list's CSV. These files are
  people's personal details: keep them to committee business and delete
  them afterwards.
- **Admin → People → Mailing list** shows which website accounts are on
  `mss-members`. The site can't read Mailman itself (SRCF lists have no
  export and sit behind the SRCF login), so a list admin signs in to the
  list's admin pages, opens its subscriber list
  (https://lists.srcf.net/mailman/roster/mss-members: everyone on one page,
  members who chose to hide included), copies the whole page and pastes it
  into the site, which picks out the addresses ("someone at example.com"
  too) and leaves out the list's own. (The Membership List works as well
  once General options → "Maximum number of members to show on one page" is
  more than the list has; one page of a split Membership List is refused.
  Don't use Mailman's "who" email command: it sends the list's admin
  password by email.) The page checks the paste against Mailman's own count
  and says if anything is missing.
  That copy is "the most recent list": each account then shows as on it,
  not on it, or stopped the mailer but still on it, and the Members page
  has the same badges and a "Not on the mailing list" filter. "Download
  the addresses to add" gives everyone who gets the mailer but isn't on
  the list (and, ticked, the old list's people), for Mailman's Mass
  Subscription page; "Mark them as added" then records them ("Not used"
  forgets a download that wasn't). Taking off works the same way through
  Mass Removal, for everyone the mailer mustn't reach: accounts that opted
  out, are banned or were closed, and old-list people who unsubscribed (a
  Cambridge address's two spellings count as one mailbox throughout).
  Deleting an account, however it's deleted, queues both spellings of its
  address to take off, whether or not the site's copy has it; so does a
  member moving to a new address, when the list may have the old one, and
  someone only on the list asking to leave on the unsubscribe page (the
  address is emailed to say so). These wait at the top of the page and go
  into "Download the addresses to take off"; marking that file done clears
  the ones it had. Nothing the mailer still reaches, through an account or
  the old list, is ever taken off. A paste much smaller than the last one
  asks first, in case it was only one page; a part of the list pasted with
  the box ticked adds to the copy without counting as a fresh one.
- **Setting up `mss-members` (once, before anyone is added).** The
  Mailing list page links to each of these:
  1. Privacy options → Subscription rules: "What steps are required for
     subscription?" → Confirm and approve (otherwise anyone can join by
     emailing mss-members-request), and "Who can view subscription list?"
     → List admin only.
  2. Privacy options → Sender filters: "By default, should new list member
     postings be moderated?" → Yes, and "Action to take when a moderated
     member posts to the list" → Reject. Leave "Action to take for postings
     from non-members for which no explicit action is defined" on Hold. For
     anyone already on the list: Membership List → "Set everyone's
     moderation bit" → On → Set.
  3. Archiving options: "Is archive file source for public or private
     archival?" → private, then check
     https://lists.srcf.net/pipermail/mss-members/ no longer opens without
     a login. (It opened for anyone on 12 Oct 2026, and the What's On lists
     members-only events.)
  4. General options: "Send monthly password reminders?" → No.
  5. Non-digest options: add to "Footer added to mail sent to regular list
     members": To leave this list, email mss-members-request@srcf.net from
     the address this came to, with the subject unsubscribe, and reply to
     the confirmation it sends. (The list's own pages need an SRCF or
     University login, which some old-list people don't have.)
  6. Keep the mailer's own addresses off the list: the one it sends from
     (`mss-admins@srcf.net` unless `.env` names another) and the society's
     contact address (its Reply-To). Mailman treats a post from a member's
     address as that member's, so it would skip approval, or be rejected
     once members are moderated. The Mailing list page warns if either
     turns up.
- **Posting the mailer to the list.** Send with "One address" (it starts on
  the list). Mailman holds it, because the site isn't a subscriber, and
  emails mss-admins. The waiting-posts page
  (https://lists.srcf.net/mailman/admindb/mss-members) groups held posts by
  sender, and Accept there releases every post held from that address. If
  yours (check its subject and time) is the only one, choose Accept; if
  anything else is held from it, open yours by its number, choose
  Approve, and Discard the rest. Leave the boxes to add the sender to a
  filter or ban it unticked: anyone can forge a From address, so never add
  the site's address to the list's accepted senders. The site
  won't send the same mailer to the list and to a website audience within
  ten minutes, but a held post can be approved much later, so send each
  What's On to the list or to the website's audiences, not both. The mailer
  is a designed (HTML) email: see "November update" below for the one
  setting the list needs.
- **gunicorn 23.** Step 2's `pip install` brings it in. With
  `header_map = "drop"` in `gunicorn.conf.py` it ignores look-alike
  headers such as `X_MSS_Remote_User`, which older gunicorn read as the Raven
  login header that Apache removes. Site health's "Nobody can fake a Raven
  login" tests exactly this, from outside, through Apache.

- **Messaging is now off between members by default.** Everyone can still
  message a committee admin and the host of an event they're going to. If
  the committee prefers the old behaviour, switch it on the panel's
  Messages tab; or enable individual members from the Members tab.
- **Term dates:** enter the Full Term start dates on Content → Navigation so
  the calendar labels term weeks.
- **Testimonials** is a new public page under About. Hide the tab on Content
  → Navigation until the first testimonials are approved, if you'd rather.
- **Poster maps** need a free Geoapify key pasted into the Super admin tab;
  without one, posters have no map and the poster studio says why. The
  first poster for each event takes a few seconds longer while the venue is
  looked up. If a map shows the wrong spot, name the college, building or
  street in the event's location.
- **The menu changed.** "What's on" is now a plain Event Calendar link.
  Supper Club and every other tag are listed under About → Groups, and the
  Winter Ball moved under About. Old tag-page links redirect.
- **Static files copy themselves into place on every restart.**
  `run_on_srcf.sh` runs `manage.py sync_static`, which compares file
  contents (so ZIP and WinSCP deploys work) and copies into
  `DJANGO_STATIC_ROOT`, the folder Apache serves. Every stylesheet link
  carries a new version stamp, so browsers fetch fresh copies. The Site
  health page checks both the copy and what visitors are actually served,
  file by file. If a copy fails the site still starts and the page says so.
- **The launcher refuses to start a half-configured site.** Without a
  readable `.env`, or with one not set up for production, it stops instead
  of starting in development mode.
- **The ☰ icon is gone.** Phones get a "Menu" link in the header (and,
  for logged-in members, a Menu tab at the bottom), both opening a page
  that lists the whole site.
- **The old mailing list lives on the site.** Admin → People → Old mailing
  list imports the committee's spreadsheet of addresses (.xlsx or .csv,
  addresses in any column; nothing is duplicated or overwritten on a
  re-import), shows who has since joined the website (matched by email or
  by CRSid) and downloads the rest as CSV. The Mailer tab can send to
  website members, the old list (everyone, or only those not yet on the
  website), both at once with each person reached once, or one address.
  Anyone can stop the mailer for an address at /unsubscribe/ (they are
  emailed a link to undo it). New table: run `migrate`. Keep the
  spreadsheet itself out of the repository and off the server.
- **The mailer sends to members directly.** "Every member with an email
  address" (the default) bcc's them in batches of 50 — no Mailman list is
  needed; "One address" remains for a list or a check. Members can opt out
  with "Email me the What's On mailer" on their profile (a new column, so
  run `migrate`), every copy carries an unsubscribe line and shows only the
  society's address as its recipient, and the admin who presses Send gets
  a copy of each version (one for members, one for the old list). The tab says whether mail leaves
  the server and has a "Send a test to me" button. Delivery needs
  `REAL_EMAIL=true` in `.env` (mail then goes through the SRCF's own mail
  server on localhost); without it "Send" only writes to the log. Set
  `DEFAULT_FROM_EMAIL="MSS <mss-admins@srcf.net>"` (quoted: `.env` is read
  by bash and an unquoted `<` stops the service from starting; this is also
  the fallback when the variable is unset): mail from the SRCF claiming to
  come from another domain is likely to be refused or junked by Gmail and
  Outlook. (`mss-webmaster@srcf.net`, the address earlier versions used, is
  by default an alias of `mss-admins@srcf.net`, so either reaches the
  admins.) Watch "Recent sends" after the first real send: a failed batch
  means the mail server refused it, and the error text says why.
- **Pictures on pages.** Admin → Content → Pictures takes uploads (shrunk
  on the way in, served to everyone) and shows the line to paste into a
  page. Every Markdown box now has a toolbar and a live preview.
- **Poster text can no longer run off the sheet.** Each line records the
  width it was laid out for; a viewer whose browser substitutes a font
  (say, static files missing on the server) gets any overflowing line
  squeezed to fit, and a line that fits is left exactly as the font draws
  it. Emoji and non-Latin text are measured honestly, and a long tag
  name is trimmed before it reaches the lion.
- **Organisers can hide the RSVP list.** "Show who's going" on the event
  form; the count always shows, and the organiser and admins still see
  the names.
- **"Draft with AI" takes instructions.** A box on the Mailer tab shapes
  the tone, length and order of an issue; the society's tone of voice and
  the rules about dates and links still apply.
- **Every page is editable from Admin → Content → Pages.** The tab is a
  tree of the site's menus. Each fixed page (Home, About, Community
  policies, the Winter Ball, the Guide front page and so on) has an "Edit
  this page" button that opens all of its wording on one screen, with one
  Save; the November update below describes that screen. Custom pages can
  be moved between menus and re-ordered. The About introduction that used
  to live in the Django admin is carried across by a migration.
- **Surveys** are new, under Members portal → Surveys and Admin → People →
  Surveys. A society admin creates a survey and names the members who run
  it; they write the questions, open it, see the results and send
  reminders. The `close_polls` cron line below closes surveys too.
- **Polls close on time** even when nobody visits if this cron line runs on
  `sinkhole` (`crontab -e`):
  ```
  */15 * * * * cd /path/to/portal && set -a && . ./.env && set +a && .venv/bin/python manage.py close_polls
  ```
  It prints nothing unless it closed something, so cron only mails you then.

Two commands help you understand the live data without touching it:
`manage.py profile_audit` lists accounts that never finished signing up and
why, and the panel's Members tab now shows the same thing with a Remind
button.

## Mid-October update: calendar, mailing list, Health, space saver

- **The calendar looked like a plain list** because Apache was still
  serving the stylesheets from 4 September: `DJANGO_STATIC_ROOT` wasn't in
  `.env`, so each restart copied new styles into a folder Apache never
  reads. The portal now finds `public_html/static` beside its own folder by
  itself, so the restart after this update puts the current styles live.
  If pages still look old afterwards, Admin → Health says why; most often
  it's the folder's permissions (one-time step 3). The calendar's List view
  (what phones see) is now dated cards.
- **One migration** (panel 0006, the old list's archive) runs on restart.
- **Admin → Health** is its own tab next to Overview. It opens with one
  sentence, then only what needs sorting out, each with what to do and
  whose job it is; the rest folds away.
- **People → Mailing list** leads with its status and two cards. Each card
  is three steps, and its “Mark them as added” / “Mark them as taken off”
  button sits in the card, greyed out until there's a download to mark.
  The set-up and sending guides start closed.
- **People → Old mailing list keeps each imported spreadsheet** as an
  archive, for admins to download (logged) or delete. The files sit under
  `media/private/`, which `/media/` never serves. Spreadsheets imported
  before this update weren't kept: import the old list again to keep a copy
  (it never duplicates anyone).
- **Events → Space saver** deletes the pictures of events that ended more
  than a week ago (the events stay), and pictures no event uses any more.
  It shows what would go first, and nothing happens until an admin presses
  the button. Members' photos and the pages' pictures are never touched.

## November update: calendar tag filter, the mailer as a designed email, Winter Ball links, lunch swaps, the page editor

### On the server

Follow "Step by step" above, as for any release: take the backup, put the
new code in place, run step 2, then **restart**. A pull alone is not
enough this time, because the restart applies three migrations and copies
the changed stylesheets and scripts into place.

| Migration file | What it does |
|---|---|
| `core/migrations/0017_siteconfig_ball_event.py` | Adds one column to the site's settings: which event the Winter Ball page shows. |
| `core/migrations/0018_about_lede_block.py` | Changes no tables. Copies a customised tagline into the About page's new "Line under the title" section, so the About page reads as before. |
| `events/migrations/0008_lunch_swap_tag.py` | Changes no tables. Adds the "Lunch Swap" tag (or adopts a tag already called that). |

There is no new cron line, no new `.env` setting and no new package. The
emails to a lunch's host go out through the existing
`process_notifications` job. Pictures added from an editor go under
`media/public/pictures/`, like those from the Pictures tab, so the existing
backup of `media/` covers them.

### Three things to check afterwards

1. **The Winter Ball page shows the right event.** Open the Winter Ball
   page and check that it shows this year's date and venue. Left to itself
   the page picks the next event that is ticked "Super event" and has
   "Winter Ball" in its title. If the page says the date is to be
   announced, the event isn't ticked or is called something else: either a
   super admin ticks "Super event" on the event's edit form, or any admin
   picks the event by hand at Admin → Content → Pages → Winter Ball →
   Choose the event. If the event is ticked "Hide from the public
   calendar", visitors who aren't logged in are asked to log in to see the
   date and venue.
2. **Mailman lets the designed email through** (once, before the mailer is
   next posted to `mss-members`; copies the website sends to members
   itself aren't affected). Open
   <https://lists.srcf.net/mailman/admin/mss-members/contentfilter> and
   either set "Should Mailman filter the content of list traffic" to No, or,
   if it is Yes: make sure `multipart/alternative`, `text/plain` and
   `text/html` are all in the list of types to pass, and set both "collapse
   multipart/alternative to its first part content" and "convert text/html
   parts to plain text" to No. Then post a test and look at it in Outlook.
   If this is wrong nothing breaks, but list readers get the plain-text
   copy, and Outlook garbles its links as it did before. The list's own
   footer may arrive as a small attachment under the email instead of as
   text. That is Mailman's doing and harmless. Leave the footer in place:
   it tells list readers how to leave (step 5 of "Setting up
   `mss-members`" above).
3. **The Lunch Swap tag has an owner.** The new tag starts with none, and
   a tag's edit form won't save without one. In Admin → Super admin →
   Tags, edit Lunch Swap and pick whoever should look after it.

### What changed

- **The calendar's tag filter folds away.** One "Filter by tag" button opens
  the list; chosen tags show beside it with a cross to remove each, and
  "Clear tags".
- **The What's On mailer is a designed email.** It now goes out as a
  designed email with a plain-text copy inside it. Links show as words and
  buttons, so Outlook can no longer turn them into long "safelinks"
  addresses. The Mailer tab's writing box has a toolbar and shows the
  email as it will arrive; "Open preview in a new tab" shows it full size.
  "Draft with AI" refuses a rewrite that changes any link, or that puts in
  an email address the draft did not have.
- **Other emails** (notifications, welcome and reminder emails, formal
  alerts, unsubscribe confirmations) get the same look and the same
  readable links. Their words are unchanged, and if the designed part
  can't be built the email still goes as plain text. A notification's
  button needs the site's address, `DJANGO_SITE_URL` in `.env` (set in the
  October release, see "One-time setup" above): without it the email goes
  out with no link at all rather than a half address nobody can press.
- **The Winter Ball event links through to the Winter Ball page.**
  Wherever the event is listed (home page, calendar, dashboard, search,
  group pages, the What's On mailer, the poster's QR code), the link
  opens the Winter Ball page, where a member books in one press. The
  event's own page stays for managing it and for the map. The page shows
  the event's end time when it has one, and "till late" when it has none.
  For an event hidden from the public calendar, the two lines a visitor
  sees in place of the date and venue can be reworded in the page editor.
- **Lunch swaps.** A member can invite a few others to lunch at their
  college from Add an event, the Lunch Swap group page or the Menu page.
  Lunches are ordinary events with the new "Lunch Swap" tag, always
  members only; the host is told each time a guest takes or gives back a
  place, and the What's On draft lists them in one short section. A lunch
  can be posted up to a year ahead. Its map looks for the college; the
  meeting point is shown in words.
- **Repeating an event keeps its time on the clock.** "Duplicate" and
  "Repeat weekly" used to move an event by an hour when the copies crossed
  the March or October clock change. A 12:30 event now stays at 12:30.
- **The page editor: every section of every fixed page, on one screen.**
  Admin → Content → Pages now has one "Edit this page" button for each
  fixed page, and the same button shows to admins on the page itself. It
  opens every part of that page in the order it appears: headings, lines
  and longer text can be changed and saved with one Save. Lists that fill
  themselves (events, the committee, testimonials) are shown too, with a
  note on where they come from or a button to the screen that edits them.
  "Back to the default wording" puts the original text back in the box;
  nothing changes on the site until Save. Emptying an optional section
  hides it, box and all; a page's title and the home page's headline can't
  be left empty. In a "one per line" list, each line needs a | between its
  two parts, or the Save is refused with the line's number. If two admins change
  the same section at once, the second is shown the other's wording
  instead of overwriting it. Supper Club, Formal Exchange, Log in and the
  waitlist page have joined the list.
- **Pictures can be added while editing.** The formatted-text boxes (fixed
  pages, custom pages, guide articles, group pages) have an "Add a picture"
  button: choose the picture, describe it, and it is uploaded, shrunk and
  put into the text. Admins, people named as a page's editor and group
  owners can add pictures; ordinary members can't, because these pictures
  are visible to everyone on the internet. Admin → Content → Pictures now
  says where each picture is used, and a picture a page still shows can't
  be deleted until it is taken off that page. The mailer has no picture
  button: emails carry no pictures.
- **Pictures are checked more strictly.** Only JPEG, PNG, WebP and GIF
  files are accepted, and nothing over 50 megapixels. This applies to
  profile and event photos as well as pictures for the pages.

## Mid-November update: invitations, a more visual dashboard

Pull and restart as usual. Two migrations run by themselves on restart:
`accounts/migrations/0009_invitations.py` (a new table for invitations and
one new column on waitlist requests) and
`accounts/migrations/0010_personal_invite_links.py` (one new column on
members and one on invitations). There is no new cron line, `.env`
setting or package.

- **Invite a member.** Every member has an invitation link and QR code of
  their own, on their dashboard and full size at Members portal -> Invite
  a member. They show the QR code to someone in person, or send the link
  by WhatsApp or any other app; nobody's address is needed and the same
  link works for any number of people. They can also type an email
  address and the site sends that person one email with a link. When the person joins, by Raven or through an
  approved waitlist request, the inviting member is credited. Admin ->
  People -> Invitations shows who has brought in the most new members, and
  the Waitlist tab shows "Invited by ..." on a request that came through a
  link. A member can send ten invitations a day, never twice to the same
  address, and never to someone who is already a member.
  Invitation links are built from `DJANGO_SITE_URL` when it is set; check
  it is set on the server so the link always carries the right address.
- **The dashboard is more visual**: a green welcome banner with the
  member's numbers, shortcut tiles, a picture-led "next up" card and
  picture cards for super events. Only `templates/dashboard/home.html` and
  `static/css/core.css` changed; `sync_static` copies the stylesheet.
- **Event descriptions take basic HTML** as well as Markdown, with the
  same toolbar and preview as the page editors. Anything unsafe (scripts,
  styles, frames) is stripped, as it is on guide and group pages.
- **The What's On mailer page is shorter.** The introduction and the long
  explanation are gone, the tone of voice is folded away, and a new draft
  is addressed to "Both: website members and the old list". The two
  warnings (mail not being delivered, a From address that is not srcf.net)
  still appear when they apply.

- **The mailer can send your own design.** Paste a complete HTML email
  (starting `<!DOCTYPE html>` or `<html>`) into the mailer's body and it
  goes out exactly as written, with the unsubscribe footer added at the
  end and a plain-text copy made from its words. The preview shows it.
  Anything else typed in the body is still Markdown, in the society's
  standard layout.
- **"Draft with AI" can write HTML.** With "Have the AI design it as an
  HTML email" ticked it turns the draft into a complete designed email,
  and an email that is already HTML is revised as HTML. As before, an
  answer that changes a link is thrown away; so is one that adds a
  picture or is cut short. Writing a whole HTML email takes the AI engine
  up to 100 seconds, so `gunicorn.conf.py` now gives a worker 120 seconds
  (it was gunicorn's default of 30). If the page gives up after about a
  minute with a gateway error, Apache's own proxy time limit is shorter
  than that: ask the AI for a shorter email, or raise `ProxyTimeout` for
  the site if the SRCF allows it.

## Late-November update: Bridgemas Formal, link names you can change, committee meetings

Follow "Step by step" above: backup, new code, step 2, **restart**. The
restart applies three migrations. There is no new cron line, `.env` setting
or package.

| Migration file | What it does |
|---|---|
| `core/migrations/0019_nav_labels_bridgemas_formal.py` | Adds one column to the site's settings: the admins' own names for the menu links. Also changes "Winter Ball" to "Bridgemas Formal" in any wording already edited on that page (Admin -> Content -> Pages). |
| `events/migrations/0009_bridgemas_formal_slug_example.py` | Changes no tables: only the example in a field's help text. |
| `minutes/migrations/0001_initial.py` | Five new tables for committee meetings: meetings, agenda items, actions, the history of changes, and the standing agenda. |

- **The Winter Ball is now the Bridgemas Formal** in the menus, the
  footer, the page itself, the admin screens and the emails. The page
  lives at `/bridgemas-formal/`; the old `/winter-ball/` address forwards
  to it, so links in emails already sent and on printed posters keep
  working.
- **Two things are not renamed for you**, because they are the
  committee's own words: the title of the event on the calendar, and
  anything written in an event description, a banner or a managed page.
  Edit the event's title by hand. "Find it for me" finds the event
  whether its title says "Bridgemas Formal" or "Winter Ball".
- **Admins can rename any built-in menu link** at Admin -> Content ->
  Navigation -> Link names. Empty a box to go back to the built-in name.
  A link keeps its address and its emoji whatever it is called. If the
  Bridgemas Formal link is renamed again, the page's title, the admin
  screens and "Find it for me" follow the new name; the words used for a
  bare link to the page in an email ("the Bridgemas Formal page") are
  fixed in `core/emailbody.py`.

- **Committee meetings** have a section of their own: Admin -> Committee.
  Building and writing them is for society admins only. It sends no
  email; publishing gives each member one bell notification.
  - *Meetings*: "New meeting" takes a title, a time and a place and
    starts the agenda from the standing agenda (editable on the same
    page), with any item the last meeting marked "Bring back to the next
    meeting". Add business by typing one item per line, e.g.
    `Budget for the formal | Jess | 15`.
  - *The meeting page* is the agenda and the minutes in one: each item
    opens to its background notes, minutes, decision and actions, and
    saves as it is typed. The strip at the top shows the stage (Agenda,
    Minutes, Approved, Published) and the one button for the next step.
    "Print view" gives a clean agenda or set of minutes to print or save
    as a PDF, as the committee's copy or the members' copy.
  - *Tagging*: in the action box, type `@` and the first letters of a
    name, pick the person, and say what they will do:
    `@Jess Jones to book the room`. Two tags make two actions.
  - *Confidential items*: tick "Confidential" on an item and it, and the
    actions under it, stay with the committee. They are never in what
    members read, on screen or in the members' print copy. The person an
    action belongs to still sees it on their own dashboard.
  - *Publishing*: once minutes are approved, "Publish to members" lets
    every logged-in member read them at Members portal -> Committee
    minutes. Members see the minutes, decisions and actions, not the
    background notes. "Unpublish" or "Reopen" takes them back.
  - *History*: every meeting has a History page showing who changed what
    and when, with the words before and after. One person's run of typing
    in one box is one entry.
  - *Search* looks through every agenda item, minute, decision and
    action, by word, person, kind of meeting and academic year.
  - *Actions* lists who agreed to do what. Open actions from earlier
    meetings show at the top of the next meeting as matters arising, and
    each member sees their own under "Needs your attention" on their
    dashboard, where they can tick them off.

After the restart, open the site logged out and check the About menu says
"Bridgemas Formal", and that `/winter-ball/` lands on the page.

## End-of-November update: password help, flairs, a simpler mailer

Follow "Step by step" above: backup, new code, step 2, **restart**. The
restart applies two migrations and copies the changed stylesheets. There
is no new cron line, `.env` setting or package.

| Migration file | What it does |
|---|---|
| `accounts/migrations/0011_flairs.py` | Two new tables: the flairs, and which member has which. |
| `core/migrations/0020_mailing_list_help_text.py` | Changes no tables: only the help text of a setting. |

- **Help someone who can't log in.** Admin -> People -> Members, then
  "Log-in help" on their row (or "Edit", then the "Help them log in"
  card). It says how they log in, whether they have a password and when
  they last logged in. Any admin can then:
  - **Email them the link**: they get a link to choose a new password,
    then log in with their email address and that password.
  - **Show me the link to send**: the same link on screen, with a ready
    message to paste into a reply or WhatsApp, for when email isn't
    getting through.
  If they wrote from a different address, put that address in the box
  first: it becomes their email on the site (and an associate's login).
  The link works once, for 3 days, and stops working if they log in
  before using it; their old password keeps working until then. Only a
  super admin can do this for a super admin's account. Every link is in
  the audit log.
- **"Forgotten your password?" on the login page.** A member types their
  email address and is emailed a link to choose a new password (it works
  once, for 3 days). A Raven account has no password to reset, so its
  owner is told to log in with Raven, and to ask the committee if Raven
  doesn't work for them any more. The page reads the same whether or not
  the address has an account, so nobody can use it to find out who is a
  member. One address gets at most 3 of these emails an hour, the site
  sends at most 40 an hour in all, and one visitor can try 10 times an
  hour. Each email is in the audit log, by "Someone on the login page".
- **Raven members can now log in with a password too**, once the
  committee sends them a link: they use the "Email and password" box on
  the login page. This is the way back in for someone who has left the
  University. The email address can be typed in any case (before this,
  "Ann@Example.org" didn't match ann@example.org). Nobody is logged out
  by the upgrade.
- **Flairs.** Admin -> People -> Flairs: make a flair (an emoji, a name,
  a colour and what it's for), then give it to members, from that page
  or from a member's page. They get a notification, and it shows on
  their profile, by their name in the members directory and on their
  dashboard. A member can hide one from their profile; only admins give
  or take them.
- **The mailer always goes to everyone**: the website's members and the
  old mailing list, each person once (what "Both" did before). The choice
  of who it goes to is gone, and so is "One address": to check a mailer,
  use "Send a test to me". The mailer never posts to mss-members@srcf.net,
  so don't send the What's On to the list as well. The download under
  the mailer is now two plain choices (everyone it reaches, and the
  people who stopped it), folded away until you need it.

After the restart: open a member's page in the panel and check the "Help
them log in" card is there, that People has a Flairs tab, and that the
login page has "Forgotten your password?" under the email login.

## December update: tables in the minutes, importing events from a spreadsheet

Follow "Step by step" above: backup, new code, step 2, **restart**. The
restart applies two migrations and copies the new scripts and styles.
There is no new cron line, `.env` setting or package.

| Migration file | What it does |
|---|---|
| `minutes/migrations/0002_text_as_html.py` | Changes no tables. Turns any agenda or minutes text already written into HTML, looking as it did. |
| `events/migrations/0010_event_imports.py` | Two new tables: uploaded spreadsheets, and the draft events from them. |

- **Agendas and minutes are formatted text.** Each box on a meeting page
  (background notes, minutes, decision) has a toolbar: bold, italic,
  underline, a heading, lists, a link, and **Table**. Inside a table,
  buttons add and delete rows and columns; Tab moves to the next cell
  and adds a row at the end. A table copied from Excel, Word or Google
  Sheets pastes as a table, with the styling left behind. "HTML" on the
  right of the toolbar edits the HTML itself. Whatever is pasted or
  typed, scripts, styles, pictures and frames are removed when it is
  saved. Tables show in the print view and in the minutes members read;
  search and the history read the words, not the HTML.
- **Import events from a spreadsheet:** Admin -> Events -> Import (admins
  only). Plan the term in Excel or Google Sheets, one row per event
  ("Download the template" gives the layout), and upload it as .xlsx or
  .csv. Each row becomes a draft: nothing is on the calendar until it is
  added.
  - The review page marks each row **Ready**, **Needs attention** (and
    says why: a tag the site doesn't have, a date it couldn't read, no
    start time, a start in the past, the same row twice in the sheet or
    in an earlier upload still waiting) or **Possible duplicate**.
  - **Possible duplicates** are rows that look like an event already on
    the calendar: the same day, and the same or a similar title ("Pub
    night" and "Pub Night at The Eagle"). "Review the duplicates" shows
    each row beside that event, field by field, with the differences
    highlighted, and three choices: **overwrite the calendar's event**
    with what the sheet fills in (anything the sheet leaves empty stays;
    people going stay on the list and are told if the time changes),
    **keep the calendar's event** (the row is dropped; Undo brings it
    back), or **they're different: add this as a new event**. "Overwrite
    them all" and "Keep the calendar's versions" do every row at once,
    so a corrected copy of a term card already on the calendar can be
    uploaded again and applied in one go. "Add all ready" never adds a
    possible duplicate.
  - Fix a row with **Fix** (or **Edit**). Tick rows to add them, set
    their tag at once, or delete them; **Add all ready to the calendar**
    does the lot.
  - Dates are read day first (3/4/2027 is 3 April); "Sat 12 Dec" and
    Excel's own dates work. Times can be 19:30, 7.30pm or a range such
    as 7-9pm; with no end time an event lasts two hours. A bare 7:30 is
    read as the evening, and the row says so.
  - Imported events are created by whoever adds them, who is also the
    host unless the sheet names a member. Upload options set a tag for
    rows without one and whether events are official or members only.

After the restart: open a meeting, check the minutes box has the
toolbar, and insert a table; then open Events -> Import and download the
template.

## If something goes wrong

- **Something is red on Site health:** each red row says what's wrong and
  who should act. On the server, the same report with all the technical
  detail is
  `set -a; . ./.env; set +a; .venv/bin/python manage.py health_check`.
- **Site shows an error after restart:** see why with
  `cd /public/societies/mss/mature-student-society && set -a && . ./.env && set +a && .venv/bin/python manage.py check`,
  and the unit's status (`... systemctl --user status <unit>`, with the
  `sudo -Hu mss` prefix when mss runs it). The commonest cause is a missing
  or unreadable `.env`: the launcher now stops rather than start without
  it, and the app refuses `DJANGO_DEBUG=true` or the default secret key.
- **"Service Unavailable" after the restart:** first look at the unit's
  status (`... systemctl --user status <unit>`): the launcher prints why it
  refused to start, most often an unreadable `.env`. If the portal is
  running, the log says whether the socket could be handed to group mss;
  when it couldn't, the socket is left open and the site works. If the
  socket *was* handed to mss and Apache still can't reach it, add
  `MSS_SOCKET_OPEN=1` to `.env`, restart, and tell David: that brings back
  the old, open socket while it's sorted out. Site health shows an open
  socket in red, because any SRCF user could then log in as anyone.
- **Need to go back:** empty the database, restore the backup, and put
  the previous code back. Emptying it first matters: a restore only
  replaces the tables in the backup, so tables this release added would
  stay behind and make the next attempt at the upgrade fail at `migrate`.
  Each `mysql` line asks for the MySQL password.
  ```bash
  mysql -h mysql -u mss -p mss -N -e "SELECT CONCAT('DROP TABLE \`', table_name, '\`;') FROM information_schema.tables WHERE table_schema = 'mss'" > /societies/mss/backups/drop-all.sql
  ( echo 'SET FOREIGN_KEY_CHECKS=0;'; cat /societies/mss/backups/drop-all.sql ) | mysql -h mysql -u mss -p mss
  gunzip < /societies/mss/backups/mss-YYYY-MM-DD.sql.gz | mysql -h mysql -u mss -p mss
  cd /public/societies/mss/mature-student-society && git checkout main   # or re-upload the previous ZIP
  # then restart as in step 3
  ```
  Members stay logged in through a restore as long as `.env` is unchanged.

## Housekeeping

- Take a backup before every upgrade; keep the last few in
  `/societies/mss/backups/` (it is private space).
- `DEPLOYMENT_SRCF.md` has the full first-time setup and the Raven details;
  this page only covers upgrading a site that already works.
