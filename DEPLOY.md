# Deploying the ad changes

Use this checklist for the VPS. It does not include secret values.

## Before the update

1. Take a database snapshot or an encrypted database dump. Keep it somewhere outside the VPS.
2. Save the current application image or release so it can be started again.
3. Confirm the payment and database environment variables are present on the VPS. The names used by this release are:

   `SQLALCHEMY_DATABASE_URI`, `SECRET_KEY`, `FLW_PUBLIC_KEY`, `FLW_SECRET_KEY`, `FLW_ENCRYPTION_KEY`, `FLW_WEBHOOK_HASH`, `BASE_URL`, `REDIS_URL`, `WEB_CONCURRENCY`, `DB_POOL_SIZE`, `DB_MAX_OVERFLOW`, `AD_DAILY_FREQUENCY_CAP`, `AD_VIEWS_PER_USD`.

4. Keep `WEB_CONCURRENCY` at `1`. The Socket.IO server needs sticky sessions at the load balancer before the app can safely use more Gunicorn workers. The Gunicorn configuration in this release fixes the worker count at one.
5. Confirm the database has enough free space for the ad event table.

## Find existing bottom banner campaigns

`dashboard-bottom` is no longer offered because the site has no render slot for it. Before migration or restart, list any paid campaigns on that placement:

```sql
SELECT id, user_id, title, status, payment_status
FROM ad_campaigns
WHERE placement = 'dashboard-bottom' AND payment_status = 'paid'
ORDER BY id;
```

Resolve any rows with the campaign owners before changing their placement. The local demo database has no paid `dashboard-bottom` campaigns. The production database was not queried from this workspace.

## Apply the database update

The new ad review, delivery event, and age-targeting migrations form the single head `c9e7a6b5d4f3`. From the application directory, with the normal VPS environment loaded, run:

```sh
flask --app runserver:app db heads
flask --app runserver:app db upgrade
flask --app runserver:app db current
```

The output of `db heads` should show one head. Keep the backup until the checks below pass.

## Restart and check

For Docker Compose:

```sh
docker compose up -d --build web
docker compose logs --tail 100 web
```

Then check these items in the site:

- The dashboard loads on desktop and mobile.
- A paid campaign waiting for approval is not visible. Approving it makes it eligible; a rejected, unpaid, out-of-date, or mismatched ad stays hidden.
- Top, sidebar, vertical, and spotlight placements appear in the dashboard or feed on both screen sizes. Impressions count after a visible second, and repeat view or click events in the same time bucket do not inflate counts.
- Feed ads remain after post 6, then every 12 posts.
- New campaigns with `AD_VIEWS_PER_USD` configured show the purchased view allowance and pace to it. Older paid campaigns without a saved allowance keep running without pacing.
- Ads with no maximum age target can reach users older than 65.
- Review the ad event table and application logs for database errors.

Leave `AD_VIEWS_PER_USD` unset to turn pacing off. The existing prices and budget limits are unchanged.

## Roll back

1. Stop the web container or switch traffic away from it.
2. Start the saved application image or release.
3. The preferred database rollback is restoring the pre-deploy snapshot. The migrations can also be reversed to the preceding revision with `flask --app runserver:app db downgrade d8e9f0a1b2c3`, but that removes ad event data and the new paid review fields. Restore the snapshot if those records must be preserved.
4. Start the prior application, then check login, dashboard loading, and payment callbacks.

Do not increase the worker count until sticky Socket.IO sessions are configured and the database connection limit has been checked against all app instances.
