# Private HTTPS conversion workers

Wait for current work to finish. This migration recreates the booth. Keep the existing storage and media mounts on Ubuntu. Use a stable private IPv4 address. Keep port 9444 off your public proxy and router forwarding rules.

## Ubuntu

Set WORKER_IP to the private Ubuntu LAN address in streaming-host/.env. Run the following from the original streaming-console folder on Ubuntu, outside the Git bind-mount view.

```sh
sh booth config -q && sh booth up -d --build
sh booth ps
sh booth worker-pair MacBook
```

Save the printed credential privately for this Mac. Repeat the last command with MacMini for the other Mac. Repeating a name revokes its previous key.

## Each Mac

From the repository root on the Mac, use the standalone remote-worker folder. You can also copy that folder alone and run from its parent directory. Replace the example address with the Ubuntu LAN IP. Run as your regular user and paste the matching key at the hidden prompt.

```sh
python3 -B ./remote-worker/worker_service.py install --https https://192.168.1.10:9444
tail -f ~/Library/Logs/ScreeningWorker.log
```

The installer checks the pinned certificate and key before replacing the background service. The LaunchAgent starts at user login, reconnects after outages and reads a private credential file in the user's Application Support folder. Check for HTTPS connected and a fresh worker in the console. After logging back in, test a short conversion with the shares unmounted on the Mac. The worker downloads the input and temporarily stores both input and output. Leave enough disk space for both plus 3 GiB. A short transfer interruption can retry a chunk. A lost lease or restart can require a fresh conversion. The queue is not restored across booth restarts.

## Maintenance

Run sh booth worker-revoke MacBook to disable a credential. After a booth certificate change, verify the host, issue new credentials and repeat the install command. Never share a key between devices or paste a key into a support message. To revert to SMB, remove WORKER_IP from the environment and .env, redeploy and restore the previous SMB worker configuration on each Mac.

## Sleep and reassignment

After 45 seconds without a progress heartbeat on an accepted HTTPS job, the booth checks for another eligible idle worker. If one is available, the booth revokes the old assignment before issuing a new one. The replacement starts from the original file. The old Mac stops its copy on reconnect.

If no replacement is available, the booth allows up to ten additional minutes for the original worker to reconnect, checking for spare capacity throughout. A surviving worker process can continue its existing conversion or file transfer. Reboots, process exits and expired assignments require a fresh start. The usual six-hour job limit still applies.
