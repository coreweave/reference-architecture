## Goal
Replace standing SSH keys on SUNK login and compute nodes with short-lived **SSH certificates** signed by your own certificate authority (CA).

- sshd accepts only certificates signed by your CA, for the right username, until they expire.
- Console-uploaded keys and `~/.ssh/authorized_keys` stop working.
- Users, groups, sudo and Slurm accounts still come from SCIM, as before.

Standard OpenSSH (`TrustedUserCAKeys`), set through the slurm chart values. No SUNK code changes.

Tested on SUNK / slurm chart **8.3.0** on CKS. A 7.x overlay is included (render-verified on 7.4.1 only).

## How it works
```
Your CA ──signs──▶ user certificate (user's key + username + expiry)

CA public key ──▶ Secret ssh-user-ca ────mounted──▶ login + compute pods
                                                     sshd trusts certificates signed by it
```
The cluster only holds the CA's **public** key. Adding or removing a CA later needs no pod restart.

## Before you start
- [ ] **Jobs that `ssh` between compute nodes will break** (for example `mpirun` with an ssh launcher, `pdsh`, DeepSpeed's default launcher). Move them to `srun` / Slurm-native launchers first.
- [ ] Certificates must use the user's **cluster username** (for example `jdoe+cw1234`, check with `id -un`), not their email.
- [ ] Try it on a non-production cluster first, if you have one.

## Setup

### Step 1: Create the CA
Already have a CA product (Teleport, Smallstep, Vault, ...)? Export its **user** CA public key as `user_ca.pub` and skip to step 2.

Otherwise:
```bash
ssh-keygen -t ed25519 -f user_ca -C "sunk-user-ca"
```
- `user_ca` = private key. Keep it safe; never put it in the cluster or git.
- `user_ca.pub` = public key. The only file the cluster needs.

> [!WARNING]
> Don't add anything else to `user_ca.pub`. Each line must start with the key type (`ssh-ed25519 AAAA...`). A stray line at the top (a note, a `cert-authority` prefix, Windows line endings) blocks **every** login.

### Step 2: Create the Secret
```bash
kubectl create secret generic ssh-user-ca -n tenant-slurm --from-file=user_ca.pub=user_ca.pub \
  --dry-run=client -o yaml | kubectl apply -f -
```
Do this **before** step 3: pods that mount it can't start without it. It holds only the CA **public** key; a Secret is used for consistency with SUNK Self-Service, which mounts CAs as Secrets.

### Step 3: Apply the slurm values
Find your release and chart version, and use the **same version** so you don't also upgrade Slurm:
```bash
helm list -n tenant-slurm     # CHART column, e.g. slurm-8.3.0 -> 8.3.0
```
Add the overlay **last**, after all your existing values files:
```bash
helm upgrade <RELEASE> oci://sunk.cwcr.io/charts/slurm --version <CHART_VERSION> -n tenant-slurm \
  -f <your values files...> \
  -f slurm-values/ssh-ca-v8.yaml          # use ssh-ca-v7.yaml on chart 7.x
```
> [!IMPORTANT]
> This **restarts the compute (slurmd) pods**, because the new CA volume changes their pod spec. Idle nodes restart within seconds; busy nodes restart when their running jobs finish. Plan the change for a quiet period.

> [!NOTE]
> If your own values already set `compute.volumes` / `volumeMounts` or the login volume lists, copy the `ssh-user-ca` entries into your lists instead (Helm replaces lists, it doesn't merge them).

### Step 4: Restart the login pod
Compute pods restart on their own (step 3). Login pods on 8.x don't, so delete them (this disconnects current login sessions):
```bash
kubectl delete pod -n tenant-slurm <LOGIN_POD>
```

### Step 5: Issue a certificate and log in
```bash
# user: create a key (once)
ssh-keygen -t ed25519 -f ~/.ssh/sunk

# CA: sign it for 8 hours (example user jdoe+cw1234)
ssh-keygen -s user_ca -I "jdoe@company.com" -n "jdoe+cw1234" -V -5m:+8h ~/.ssh/sunk.pub
#   creates ~/.ssh/sunk-cert.pub

# check the certificate
ssh-keygen -L -f ~/.ssh/sunk-cert.pub
```
| Flag | Example | What it is |
|---|---|---|
| `-I` | `jdoe@company.com` | A label for the certificate (any text). Not checked at login; it appears in the sshd log so you can see whose certificate was used |
| `-n` | `jdoe+cw1234` | The username this certificate can log in as. **Must exactly match** the user's cluster username (run `id -un` on the login node), not their email |
| `-V` | `-5m:+8h` | Valid from 5 minutes ago (allows for clock differences) to 8 hours from now |

Example output:
```text
/home/jdoe/.ssh/sunk-cert.pub:
        Type: ssh-ed25519-cert-v01@openssh.com user certificate
        Signing CA: ED25519 SHA256:... (using ssh-ed25519)
        Key ID: "jdoe@company.com"
        Valid: from 2026-12-18T11:29:08 to 2026-12-18T19:34:08
        Principals:
                jdoe+cw1234
```
`Principals` must be the cluster username. Then log in:
```bash
ssh -i ~/.ssh/sunk jdoe+cw1234@<LOGIN_HOST>
```

### Step 6: Check it worked
sshd settings on the login pod:
```bash
kubectl exec -n tenant-slurm <LOGIN_POD> -c sshd -- bash -c \
  'sshd -T | grep -E "^(authorizedkeysfile|trustedusercakeys|passwordauthentication|pubkeyauthentication) "; ls /etc/nsscache'
```
Expected output (an `Unable to load host key ... dsa_key` line above it is harmless):
```text
pubkeyauthentication yes
passwordauthentication no
trustedusercakeys /etc/ssh/trusted-user-ca/user_ca.pub
authorizedkeysfile none
group.cache
passwd.cache
shadow.cache
```
On a compute pod, run the same with `-c slurmd` instead of `-c sshd`.

Logins from our test cluster after the change:
```text
valid certificate:                 OK logged in as jdoe+cw1234 on slurm-login-0
expired certificate:               jdoe+cw1234@<LOGIN_HOST>: Permission denied (publickey).
certificate for wrong username:    jdoe+cw1234@<LOGIN_HOST>: Permission denied (publickey).
untrusted CA:                      jdoe+cw1234@<LOGIN_HOST>: Permission denied (publickey).
old key (authorized_keys):         jdoe+cw1234@<LOGIN_HOST>: Permission denied (publickey).
compute via ProxyJump:             OK logged in as jdoe+cw1234 on slurm-cpu-001
```
The login pod's sshd log shows which CA signed each accepted certificate:
```bash
kubectl logs -n tenant-slurm <LOGIN_POD> -c sshd | grep -E "Accepted|Certificate invalid"
```
```text
Accepted publickey for jdoe+cw1234 from 10.0.0.10 port 64661 ssh2: ED25519-CERT SHA256:... ID jdoe@company.com (serial 0) CA ED25519 SHA256:...
Certificate invalid: expired
```

## Day-to-day
- **Compute nodes:** jump through the login node from your laptop: `ssh-add ~/.ssh/sunk` then `ssh -J <CLUSTER_USERNAME>@<LOGIN_HOST> <CLUSTER_USERNAME>@<COMPUTE_NODE>`.
- **scp / sftp / rsync / sudo** work as before.
- **Expired certificate:** open sessions keep running; new logins need a new certificate.
- **Remove access:** stop issuing certificates to the user and keep lifetimes short (hours). Already-issued certificates work until they expire.
- **Rotate the CA:** add the new key as a new line **below** the old one in `user_ca.pub`, re-apply the Secret, move users over, then remove the old line. No restart; changes reach the pods within about 2 minutes.
  ```bash
  kubectl create secret generic ssh-user-ca -n tenant-slurm --from-file=user_ca.pub=user_ca.pub \
    --dry-run=client -o yaml | kubectl apply -f -
  ```

## Rolling back
Run the same `helm upgrade` **without** the overlay, then delete the login pod. Console keys work again. Delete the Secret afterwards.

## Troubleshooting
| Symptom | Fix |
|---|---|
| Every certificate rejected | A bad line at the top of `user_ca.pub`. Check `kubectl get secret ssh-user-ca -n tenant-slurm -o jsonpath='{.data.user_ca\.pub}' \| base64 -d`: every line must start with the key type |
| `name is not a listed principal` | Certificate uses the email; sign it for the cluster username (`jdoe+cw1234`) |
| `Certificate invalid: expired` | Issue a new certificate |
| Login pod stuck in `Init` (`secret "ssh-user-ca" not found`) | Create the Secret (step 2) in `tenant-slurm`; the pod starts within seconds |
| Old keys still work | Login pod wasn't restarted (step 4) |
| Works on login, not on compute | Your own `compute.volumes` list replaced the overlay's; add the `ssh-user-ca` entries to it |
| `helm upgrade`: `maps ... must be of type string` | You used the 7.x overlay on chart 8.x; use `ssh-ca-v8.yaml` |
| sshd log: `AuthorizedKeysCommand ... failed, status 2` | Harmless |

## Test results (SUNK 8.3.0 on CKS)
| Case | Result |
|---|---|
| Valid certificate, login and compute | ✅ accepted |
| Console key / `authorized_keys` key | ❌ rejected |
| Expired, wrong username, or untrusted CA | ❌ rejected |
| Add / remove a CA, no restart | took effect in ~20–50 s / ~1 min |
| ProxyJump to compute, agent forwarding, sudo, scp, sftp, rsync | ✅ work |
| Certificate expires during a session | session continues, new login rejected |
| Bad line at the top of the CA file | ❌ all logins rejected |
| Secret missing | login pod can't start until it's created |
| Rollback | Console keys work again |

## Limitations
- SUNK Self-Service isn't covered.
- You run and support your own CA; CoreWeave doesn't.
- This controls *how* users log in. To also limit *who can reach* port 22, combine it with a network restriction on the login Service.
