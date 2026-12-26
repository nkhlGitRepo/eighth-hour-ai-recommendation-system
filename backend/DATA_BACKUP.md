# Keeping the engine's data through restarts

The engine runs on Render's free plan, which erases its disk on every deploy and restart. With this
switched on, the engine keeps an encrypted copy of its data in a free Postgres database and puts it
back each time it starts. The engine itself stays on Render, unchanged.

It is off until `BACKUP_DATABASE_URL` is set. Code: `py_src/persistence/backup.py`.

## Setting it up (once, about 5 minutes)

1. Sign up at [neon.com](https://neon.com) on the **Free** plan. It doesn't ask for a card.
2. Create a project. Pick the region your Render service is in (shown on the service's page), so
   Oregon in Render means **AWS US West (Oregon)** in Neon.
3. In the project, click **Connect**, switch **Connection pooling** off, and copy the connection
   string. It starts with `postgresql://` and contains a password, so treat it like one: never put
   it in this repository, an email or a chat.
4. In Render, open **eighth-hour-api → Environment**, add `BACKUP_DATABASE_URL` with that string, and
   choose **Save only**. The other two save buttons restart the engine.
5. Deploy the version of the engine that contains this feature.
6. Open `https://eighth-hour-api.onrender.com/health`. `"backup"` should say `"state": "ok"` and
   `"restored": true`.

`MYSTYLE_SERVER_KEY` has to be set in Render too, which it already is for the store. The copy is
encrypted with a key made from it, so **changing it makes the saved data unreadable**.

**The first deploy still starts empty.** The version running before it has no way to save its data.
Every restart after that one keeps everything.

## What is kept

Every table in the engine's database: style profiles, quizzes in progress, consent records, fit
checks, fit feedback, and the demo site's accounts and sign-ins. A table added
by a future feature is included automatically, as long as it has a primary key
(`tests/test_data_backup.py` fails if one doesn't).

| Situation | What can be lost |
|---|---|
| Deploy or normal restart | Nothing |
| Engine killed without warning | The last second or two of changes; up to 30 minutes of failed sign-in counts |
| Neon unreachable | Nothing while the engine keeps running: it carries on and catches up. A restart during the outage loses what hadn't been saved yet, and older data returns once Neon does |

Request limits (how many scans or requests someone has made this hour) live in memory and still
start again with each restart.

## Deleting a customer's data

Deleting a profile removes it from the copy as well, and only reports success once that is done. If
Neon can't be reached she is asked to try again in a few minutes. Neon's own undo history keeps the
encrypted remains for up to 6 hours.

Because data no longer disappears at restarts, profiles are now kept until the customer or the store
deletes them. Check that the store's privacy policy says so, and lists Neon as a provider that stores
encrypted customer data.

## Limits of the free plan

1 GB of storage, 5 GB of downloads and about 400 waking hours a month. Going over never costs
anything: Neon stops accepting changes or pauses until the next month, and doesn't delete anything.
The database sleeps after 5 idle minutes, and changes that matter little are saved in half-hourly batches so
they don't keep it awake. `/health` never wakes it, so UptimeRobot's checks don't use up any hours.

If `/health` says `"failing"`, look at Neon's dashboard first: the limits and any outage show there.
