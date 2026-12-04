# Security

## Reporting a problem

Please don't describe a security problem in a public issue, discussion or pull request.

- **Preferred:** report it privately on GitHub: open this repository's **Security** tab and choose **Report a vulnerability**.
- **If that button isn't there:** open an issue titled "Private security contact, please" that says nothing about the problem itself, and you'll be given a private way to send the details.

Helpful details: what you found, how to reproduce it, and what someone could do with it. Please don't test against other people's data, send large numbers of requests, or try to read or change subscribers' details.

You should hear back within a week. Once it's fixed, you'll be told, and credited if you want to be.

## What's covered

Only the current code on the `main` branch, which is what runs on the live site (https://moodforecastai-production.up.railway.app). Older commits and other branches aren't maintained.

In scope: the site and its API, the daily email and its confirm/unsubscribe links, and this repository's code and configuration. Out of scope: the services the app relies on (Open-Meteo, OpenStreetMap/Nominatim, Brevo, Railway, GitHub), which have their own reporting routes.
