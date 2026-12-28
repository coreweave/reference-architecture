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

CA public key ──▶ ConfigMap ssh-user-ca ──mounted──▶ login + compute pods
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

> [!CAUTION]
> sshd trusts **every** certificate this CA signs whose username matches an account on the cluster. If the CA also issues certificates for other systems, those certificates could log in here too. Before reusing a CA, check which usernames it can issue and for how long. Prefer a **dedicated SUNK user CA** when environments must stay isolated, with a policy that ties each person to their approved cluster username and caps the lifetime (hours, not days). The lifetime is set by the CA, not by SUNK.

Otherwise:
```bash
ssh-keygen -t ed25519 -f user_ca -C "sunk-user-ca"
```
- `user_ca` = private key. Keep it safe; never put it in the cluster or git.
- `user_ca.pub` = public key. The only file the cluster needs.

> [!WARNING]
> Don't add anything else to `user_ca.pub`. Each line must start with the key type (`ssh-ed25519 AAAA...`). A stray line at the top (a note, a `cert-authority` prefix, Windows line endings) blocks **every** login.

### Step 2: Create the ConfigMap
```bash
kubectl create configmap ssh-user-ca -n tenant-slurm --from-file=user_ca.pub=user_ca.pub \
  --dry-run=client -o yaml | kubectl apply -f -
```
Do this **before** step 3: pods that mount it can't start without it. It holds only the CA **public** key, so a ConfigMap is enough. Prefer a Secret? See [Using a Secret instead](#using-a-secret-instead).

> [!CAUTION]
> **Write access to this ConfigMap = the power to log in as anyone.** Whoever can update it can add their own CA, and changes take effect on login and compute pods within minutes, without a restart. Limit `update`, `patch` and `delete` on configmaps in `tenant-slurm` (including service accounts with namespace-wide rights) to the admins or automation that rotate the CA. Check who can today:
> ```bash
> kubectl auth can-i update configmap/ssh-user-ca -n tenant-slurm --as=<USER_OR_SA>
> ```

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
Private keys never change hands: the user sends only a **public** key, and the CA admin sends back only the **certificate**. (CA products automate this with a single login command; this is the manual flow with `ssh-keygen`.)

**User:** create a key once, and send `sunk.pub` to the CA admin.
```bash
ssh-keygen -t ed25519 -f ~/.ssh/sunk        # creates ~/.ssh/sunk (keep private) and ~/.ssh/sunk.pub (send this)
```

**CA admin** (on the CA host): confirm the requester's cluster username, then sign the public key you received.
```bash
ssh-keygen -s user_ca -I "jdoe@company.com" -n "jdoe+cw1234" -V -5m:+8h jdoe-sunk.pub
#   creates jdoe-sunk-cert.pub; send it back to the user
```

**User:** save the certificate next to the key as `~/.ssh/sunk-cert.pub`, then check it.
```bash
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
  'sshd -T | grep -E "^(authorizedkeysfile|authorizedkeyscommand|trustedusercakeys|passwordauthentication|pubkeyauthentication) "; ls /etc/nsscache'
```
Expected output (an `Unable to load host key ... dsa_key` line above it is harmless):
```text
pubkeyauthentication yes
passwordauthentication no
trustedusercakeys /etc/ssh/trusted-user-ca/user_ca.pub
authorizedkeyscommand /usr/local/share/nsscache-authorized-keys-command.py
authorizedkeysfile none
group.cache
passwd.cache
shadow.cache
```
On a compute pod, run the same with `-c slurmd` instead of `-c sshd`.

sshd has two ways to find standing keys, and both must be empty:
- `authorizedkeysfile none`: `~/.ssh/authorized_keys` is ignored.
- `authorizedkeyscommand`: SUNK's nsscache helper still runs, but it reads Console keys from `/etc/sshkey.cache`, which no longer exists (no `sshkey.cache` above). It returns no keys and exits with status 2, which is the harmless `AuthorizedKeysCommand ... failed, status 2` line in the sshd log. If `sshkey.cache` is still listed, Console keys still work.

Then confirm with a real login: from a fresh terminal, use **only** a Console key that worked before, with no certificate, no agent and no reused connection. It must be rejected on login and on compute:
```bash
ssh -o IdentitiesOnly=yes -o IdentityAgent=none -o CertificateFile=none -o ControlPath=none \
  -i ~/.ssh/<OLD_CONSOLE_KEY> jdoe+cw1234@<LOGIN_HOST>
# Expected: Permission denied (publickey).
```

**Cutover is complete only when every login and compute pod runs the new config.** Busy compute pods restart only after their jobs finish, and until then old keys still work on them. List pods that haven't moved yet:
```bash
kubectl get pods -n tenant-slurm -o json | jq -r '.items[]
  | select(any(.spec.containers[]; .name=="sshd" or .name=="slurmd"))
  | select(all(.spec.volumes[]?; .name!="ssh-user-ca")) | .metadata.name'
# Expected: no output
```

Logins from our test cluster after the change:
```text
valid certificate:                 OK logged in as jdoe+cw1234 on slurm-login-0
expired certificate:               jdoe+cw1234@<LOGIN_HOST>: Permission denied (publickey).
certificate for wrong username:    jdoe+cw1234@<LOGIN_HOST>: Permission denied (publickey).
untrusted CA:                      jdoe+cw1234@<LOGIN_HOST>: Permission denied (publickey).
old key (authorized_keys):         jdoe+cw1234@<LOGIN_HOST>: Permission denied (publickey).
old Console key, login:            jdoe+cw1234@<LOGIN_HOST>: Permission denied (publickey).
old Console key, compute:          jdoe+cw1234@slurm-cpu-001: Permission denied (publickey).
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
- **Rotate the CA:** add the new key as a new line **below** the old one in `user_ca.pub`, re-apply the ConfigMap, move users over, then remove the old line. No restart; changes reach the pods within about 2 minutes.
  ```bash
  kubectl create configmap ssh-user-ca -n tenant-slurm --from-file=user_ca.pub=user_ca.pub \
    --dry-run=client -o yaml | kubectl apply -f -
  ```

## Using a Secret instead
Works the same way; use it if your policy keeps all auth config in Secrets. Change two things:
1. Step 2: `kubectl create secret generic ssh-user-ca ...` (same flags).
2. In the overlay, replace each `configMap: {name: ssh-user-ca}` with `secret: {secretName: ssh-user-ca}`.

The RBAC caution in step 2, the rollback check and the troubleshooting commands then apply to the Secret (`secret` instead of `configmap`, and `.secret.secretName` in the jq filter).

## Rolling back
1. Run the same `helm upgrade` **without** the overlay. If you copied the `ssh-user-ca` entries into your **own** volume lists (step 3 note), remove them from your values too; dropping the overlay doesn't remove them.
2. Delete the login pod. Compute pods restart on their own (busy ones after their jobs finish). Console keys work again on each pod once it has restarted.
3. Delete the ConfigMap **only when no pod references it**. Deleting it earlier stops those pods from starting again:
   ```bash
   kubectl get pods -n tenant-slurm -o json | jq -r '.items[]
     | select(any(.spec.volumes[]?; .configMap.name=="ssh-user-ca")) | .metadata.name'
   # Expected: no output. Then: kubectl delete configmap ssh-user-ca -n tenant-slurm
   ```

## Security considerations
| Risk | What to do |
|---|---|
| A shared CA lets in certificates issued for other systems | Use a dedicated SUNK user CA, or restrict which usernames the CA issues (step 1) |
| Anyone who can edit the `ssh-user-ca` ConfigMap can trust their own CA | Restrict write access with RBAC (step 2) |
| Old keys keep working on pods that haven't restarted | Don't treat the cutover as done until every pod has moved (step 6) |
| A leaked certificate can't be revoked on its own | Keep lifetimes short (hours); stop issuing to the user; remove the CA line if the CA is compromised |
| CA private key compromise = access to every account | Keep it offline or in an HSM / CA product; never in the cluster or git |
| Forwarded agents on the shared login pod can be used by root/sudo users | Prefer ProxyJump from the workstation over `ssh -A` |
| Port 22 still reachable from the internet | Combine with a network restriction on the login Service (IP allow-list or Tailscale) |

## Troubleshooting
| Symptom | Fix |
|---|---|
| Every certificate rejected | A bad line at the top of `user_ca.pub`. Check `kubectl get configmap ssh-user-ca -n tenant-slurm -o jsonpath='{.data.user_ca\.pub}'`: every line must start with the key type |
| `name is not a listed principal` | Certificate uses the email; sign it for the cluster username (`jdoe+cw1234`) |
| `Certificate invalid: expired` | Issue a new certificate |
| Login pod stuck in `Init` (`configmap "ssh-user-ca" not found`) | Create the ConfigMap (step 2) in `tenant-slurm`; the pod starts within seconds |
| Old keys still work | That pod hasn't restarted yet: delete the login pod (step 4); for compute, wait for jobs to finish. Check with the cutover command in step 6 |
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
| ConfigMap missing | login pod can't start until it's created |
| Rollback | Console keys work again |

## Limitations
- SUNK Self-Service isn't covered.
- You run and support your own CA; CoreWeave doesn't.
- This controls *how* users log in. To also limit *who can reach* port 22, combine it with a network restriction on the login Service.
