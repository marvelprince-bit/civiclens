# Deploy CivicLens on a server (live), then improve it in place

## Once
1. GitHub: an empty repository `civiclens` holds the code. The server installs from it, and every improvement is pushed there.
2. A server: Ubuntu 24.04, 2 CPU, 4 GB memory or more, with a public IP. Any provider. Choose a region close to Nigeria if offered.
3. Optional: a domain, with an A record pointing to the server's IP. Without one, `<ip>.sslip.io` is used.
4. On the server (the provider's web console or SSH), paste:

       curl -fsSL https://raw.githubusercontent.com/marvelprince-bit/civiclens/main/deploy/install.sh | sudo bash -s -- your-domain.ng

   (leave out `your-domain.ng` to use sslip.io). It installs everything, creates the keys, runs the tests, starts the service behind HTTPS (Caddy),
   turns on the firewall and a daily backup, and prints the live address, the receipt public key, and the WITNESS PRIVATE KEY once.
   Save that private key offline. It is not kept on the server.

## Every improvement
    sudo civiclens-update      pulls the newest code, runs the tests, switches over; rolls back by itself if a test or the restart fails
    sudo civiclens-status      running or not, captures, witnesses, public history, checkpoints, disk, last backup
    sudo civiclens-backup      a backup now (also runs daily; keeps 14 days in /var/backups/civiclens; copy them off the server)

## What runs where
- Code: /opt/civiclens/src (from GitHub). Evidence and history: /var/lib/civiclens (owned by the service user, write-once evidence).
- Keys: /etc/civiclens/civiclens.env, readable by root only (receipt key, checkpoint signing key, witness PUBLIC key). The witness private key is never on the server.
- The service runs as the user `civiclens` with a read-only system, private /tmp, and write access only to /var/lib/civiclens. Only ports 22, 80 and 443 are open.
- Rate limits use the phone's real address from Caddy (trust_proxy), held in memory as a salted hash, never stored.

## Tested before release
The install script was run end to end on Ubuntu 24.04 with the system service manager and firewall simulated: packages, user, code from git, keys (generated once, witness private key not stored anywhere), settings, service file, Caddy file, selfcheck, tests, start, health check, safe re-run. The update script was tested with a deliberately broken commit (rolled back by itself) and a good one (applied). Not yet run on a real cloud server with real DNS and a real certificate.
