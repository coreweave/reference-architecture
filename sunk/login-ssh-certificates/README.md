## Goal
Replace standing SSH keys on SUNK login and compute nodes with short-lived **SSH certificates** issued by the customer's own certificate authority (CA).

By default, users upload an SSH key to the CoreWeave Console, nsscache syncs it to the login and compute pods, and the key works until someone deletes it. With this setup:

- sshd accepts only certificates signed by a CA the customer controls, for the matching username, and only until they expire.
- Console-uploaded keys and `~/.ssh/authorized_keys` are ignored.
- Users, groups, sudo and Slurm accounts still come from SCIM through nsscache, as before. Only how users prove who they are changes.

No SUNK code changes are needed; this is standard OpenSSH (`TrustedUserCAKeys`) configured through the slurm chart values.

Tested with: SUNK operator and slurm chart **8.3.0** on CKS (Kubernetes 1.37), OpenSSH 9.6p1 in the SUNK images. Values for slurm chart **7.x** are included but only render-verified against 7.4.1 (see [Versions](#versions)).

## How it works
```
Customer CA ──signs──▶ user certificate (user's public key + username + expiry + CA signature)
     │
     └─ CA public key ──▶ ConfigMap ssh-user-ca ──mounted──▶ /etc/ssh/trusted-user-ca/user_ca.pub
                                                              (login and compute pods)

ssh with certificate ──▶ sshd checks:  1. signed by a CA in user_ca.pub?
                                       2. within its validity window?
                                       3. a principal equals the login username?
                                       4. client holds the matching private key?
                                       all yes ──▶ logged in as the SCIM user
```
- The cluster only ever holds the CA's **public** key.
- sshd reads the CA file on every login, and the ConfigMap is mounted as a directory, so adding or removing a CA takes effect without restarting pods.
- Removing the `sshkey` nsscache map stops Console keys from being synced, and `AuthorizedKeysFile none` makes sshd ignore `~/.ssh/authorized_keys`.

## Pre-Reqs
- SUNK Standard (Helm) with SCIM user provisioning through nsscache. SUNK Self-Service is not covered (see [Limitations](#limitations)).
- Your existing slurm values files. The overlay must be passed **last**, together with all of your other `-f` files.
- Helm 3.13 or later for `--dry-run=server` (with older Helm, use plain `--dry-run`).
- An SSH certificate authority that issues standard OpenSSH user certificates. Common choices: an SSH CA product tied to your IdP (for example Teleport, Smallstep `step-ca`, HashiCorp Vault's SSH secrets engine), or `ssh-keygen` for testing.
- The CA's **public** key (one line, for example `ssh-ed25519 AAAA... my-user-ca`). Never share or upload the CA private key.
- The CA must put each user's **cluster username** in the certificate's principals. That is the SCIM POSIX username, which includes the org suffix, for example `jdoe+cw1234`, not the user's email. Check a user's name with `id -un` on the login node.

## Before you start
Once compute pods restart with these values, Console keys and `~/.ssh/authorized_keys` stop working there, even before you restart the login pods. Check these first:

- [ ] **Jobs that `ssh` between nodes.** Anything a job launches over SSH from one compute node to another (for example `mpirun` with an ssh launcher, `pdsh`, DeepSpeed's default multi-node launcher, Horovod with ssh, or scripts that `ssh` to peers) relies on keys in the shared home's `~/.ssh/authorized_keys` and fails after the change: a batch job has no certificate or forwarded agent. Move these jobs to Slurm-native launch first, for example `srun`, `mpirun` under Slurm/PMIx, `torchrun` started by `srun`, or `deepspeed --launcher slurm`.
- [ ] **The CA issues working certificates.** Issue a certificate to a test user with their exact cluster username as principal and check it with `ssh-keygen -L -f <cert>` (Using it, below).
- [ ] **Users have certificates before the cutover**, and know how to log in with them.
- [ ] **Try it on a non-production cluster first**, if you have one.

## Setup

### 1. Validate the CA public key file
Put the CA public key(s) in a file, one key per line, each line in the form `<key-type> <base64-key> [comment]` with nothing in front of the key type. If the file came from Windows, remove carriage returns first (`sed -i.bak 's/\r$//' user_ca.pub`). Then check **every** line (run in bash):
```bash
bad=0; keys=0
while IFS= read -r line || [ -n "$line" ]; do
  case "$line" in ''|'#'*) continue ;; esac
  case "$line" in
    ssh-ed25519\ *|ssh-rsa\ *|ecdsa-sha2-nistp256\ *|ecdsa-sha2-nistp384\ *|ecdsa-sha2-nistp521\ *|\
    sk-ssh-ed25519@openssh.com\ *|sk-ecdsa-sha2-nistp256@openssh.com\ *) ;;
    *) echo "INVALID (must start with a key type): ${line:0:60}"; bad=1; continue ;;
  esac
  read -r ktype kdata _ <<< "$line"            # validate only "<key-type> <base64>", like sshd
  if printf '%s %s\n' "$ktype" "$kdata" | ssh-keygen -l -f - >/dev/null 2>&1; then keys=$((keys+1))
  else echo "INVALID key: ${line:0:60}"; bad=1; fi
done < user_ca.pub
[ "$keys" -gt 0 ] || { echo "INVALID: no CA keys in file"; bad=1; }
[ "$bad" -eq 0 ] && echo "OK: $keys CA key(s)" || echo "FIX THE FILE BEFORE APPLYING"
```
Only apply the file when it prints `OK`. RSA CAs must sign with `rsa-sha2-256` or `rsa-sha2-512`: OpenSSH 8.2 and later reject SHA-1 (`ssh-rsa`) certificate signatures by default, so certificates from such a CA are rejected even though the key passes this check. Don't rely on `ssh-keygen -l -f user_ca.pub` alone: it silently skips lines it can't parse and still exits 0, and it also accepts lines with options or host names in front of the key (`restrict ...`, `host.example.com ...`), which the CA file doesn't allow; and if the second field isn't a valid key it may fall back to a later one. sshd **stops reading the file at the first line it can't parse**, so a bad line above the real CA rejects every certificate.

### 2. Create the ConfigMap (before the values)
```bash
kubectl create configmap ssh-user-ca -n <SLURM_NAMESPACE> --from-file=user_ca.pub=user_ca.pub \
  --dry-run=client -o yaml | kubectl apply -f -
```
The same command updates the ConfigMap later (rotation). Or apply `manifests/ssh-user-ca-configmap.yaml` after replacing `<CA_PUBLIC_KEY>` with your validated key. **Applying it with the placeholder still in it rejects every login**: the pods start normally, but the file holds no valid CA and Console keys are already disabled. Prefer `--from-file` on the file you validated in step 1.

Create it first: login and compute pods that mount it can't start while it's missing (see [Troubleshooting](#troubleshooting)).

### 3. Add the slurm values
Find your release and the chart version it runs, and use that **same version** in every `helm template`, `helm upgrade` and rollback command below, so applying this doesn't also upgrade Slurm:
```bash
helm list -n <SLURM_NAMESPACE>        # CHART column, for example slurm-8.3.0 -> <CHART_VERSION> = 8.3.0
```
If you deploy from a local chart archive, use that same archive instead of `--version`.

Use the overlay for your chart version:

| slurm chart | Overlay |
|---|---|
| 8.x | `slurm-values/ssh-ca-v8.yaml` (tested on 8.3.0) |
| 7.x | `slurm-values/ssh-ca-v7.yaml` (render-verified on 7.4.1) |

Before layering the overlay, check what your values already set:
- **Lists are replaced, not merged.** If your values set `compute.volumes` / `compute.volumeMounts` or the login volume lists, add the `ssh-user-ca` entries to your own lists instead of layering the overlay's lists.
- **`login.sshdConfig`:** if your values set it as a **map**, Helm merges it with the overlay's map: your other directives stay, and the overlay wins for the keys it sets. Check that none of your remaining directives undo certificate-only login (for example `PasswordAuthentication`, `AuthorizedKeysCommand`, `AuthorizedKeysFile`). If your values set it as a **string** (the 7.x style), the overlay's map replaces it, so copy your directives into the map. Check the result in the rendered `sshd-conf` ConfigMap.

Render before applying to catch value-shape mistakes:
```bash
helm template <RELEASE> <slurm chart> --version <CHART_VERSION> -n <SLURM_NAMESPACE> -f <your values...> -f slurm-values/ssh-ca-v8.yaml >/dev/null
helm upgrade <RELEASE> <slurm chart> --version <CHART_VERSION> -n <SLURM_NAMESPACE> -f <your values...> -f slurm-values/ssh-ca-v8.yaml --dry-run=server >/dev/null
```

### 4. Apply and roll the pods
```bash
helm upgrade <RELEASE> <slurm chart> --version <CHART_VERSION> -n <SLURM_NAMESPACE> -f <your values...> -f slurm-values/ssh-ca-v8.yaml
```
- **Login pods:** on 8.x the login StatefulSet uses `updateStrategy: OnDelete`, so login pods **don't restart on their own**. Delete them after the upgrade; this disconnects active login sessions, so plan it with users:
  ```bash
  kubectl delete pod -n <SLURM_NAMESPACE> <LOGIN_POD>
  ```
  On 7.x the login StatefulSet renders with `RollingUpdate`, so login pods may restart automatically.
- **Compute pods** restart on their own the first time, because the new volume changes their pod spec. Idle nodes restart in phases; busy nodes restart when their jobs finish.

A pod that hasn't restarted may still run with its old sshd settings, so always verify with `sshd -T` on restarted pods (step 5).

### 5. Verify
On a **restarted** login pod (container `sshd`) and compute pod (container `slurmd`):
```bash
kubectl exec -n <SLURM_NAMESPACE> <LOGIN_POD> -c sshd -- bash -c \
  'sshd -T | grep -E "^(authorizedkeysfile|trustedusercakeys|passwordauthentication|pubkeyauthentication) "'
# Expected:
# pubkeyauthentication yes
# passwordauthentication no
# trustedusercakeys /etc/ssh/trusted-user-ca/user_ca.pub
# authorizedkeysfile none

kubectl exec -n <SLURM_NAMESPACE> <LOGIN_POD> -c sshd -- ls /etc/nsscache
# Expected: group.cache  passwd.cache  shadow.cache   (no sshkey.cache)

# Same checks on a compute pod: a replaced compute.volumes list drops the CA file here first
kubectl exec -n <SLURM_NAMESPACE> <COMPUTE_POD> -c slurmd -- bash -c \
  'sshd -T | grep -E "^(authorizedkeysfile|trustedusercakeys) "; ls /etc/ssh/trusted-user-ca/ /etc/nsscache'
# Expected: the same two settings as on login, user_ca.pub present, no sshkey.cache
```
Then log in with a certificate, and confirm a plain key is rejected. The sshd log names the CA that signed each accepted certificate:
```bash
kubectl logs -n <SLURM_NAMESPACE> <LOGIN_POD> -c sshd | grep -E "Accepted|Certificate invalid"
# Accepted publickey for <user> ... ED25519-CERT SHA256:... ID <key-id> (serial 0) CA ED25519 SHA256:<ca-fingerprint>
```

## Using it (users)
Most CA products give users a single login command that signs them in with SSO, issues a certificate and loads it into the SSH agent; after that, plain `ssh` works. With `ssh-keygen` (for testing), the steps are:

```bash
# Once per user: a key pair (can be reused; the certificate is what expires)
ssh-keygen -t ed25519 -f ~/.ssh/sunk

# CA side: sign the user's public key for 8 hours, principal = cluster username
ssh-keygen -s <CA_PRIVATE_KEY> -I "<KEY_ID>" -n "<CLUSTER_USERNAME>" -V -5m:+8h ~/.ssh/sunk.pub
#   writes ~/.ssh/sunk-cert.pub; -V -5m allows for small clock differences
ssh-keygen -L -f ~/.ssh/sunk-cert.pub          # check principals, validity and signing CA

# Log in (ssh uses sunk-cert.pub automatically when it sits next to the key)
ssh -i ~/.ssh/sunk <CLUSTER_USERNAME>@<LOGIN_HOST>
```

Optional `~/.ssh/config` entries (reach compute nodes through the login node with ProxyJump, without forwarding your agent):
```
Host sunk-login
  HostName <LOGIN_HOST>
  User <CLUSTER_USERNAME>
  IdentityFile ~/.ssh/sunk
  CertificateFile ~/.ssh/sunk-cert.pub

Host <COMPUTE_NODE>
  User <CLUSTER_USERNAME>
  IdentityFile ~/.ssh/sunk
  CertificateFile ~/.ssh/sunk-cert.pub
  ProxyJump sunk-login
```

- **File transfer:** `scp`, `sftp` and `rsync` work with the certificate like any SSH key.
- **Login → compute:** with `AuthorizedKeysFile none`, keys in `~/.ssh/authorized_keys` no longer work between nodes. Two ways in:
  - **From your workstation with ProxyJump** (preferred; your key never leaves it): use the `~/.ssh/config` entries above (`ssh <COMPUTE_NODE>`), or load the certificate into your agent (`ssh-add ~/.ssh/sunk`) and run `ssh -J <CLUSTER_USERNAME>@<LOGIN_HOST> <CLUSTER_USERNAME>@<COMPUTE_NODE>`. A `-i` on the command line isn't used for the jump to the login node, so `ssh -J` with only `-i` is rejected there.
  - **From a login shell with agent forwarding:** `ssh-add ~/.ssh/sunk` (loads the key and certificate), `ssh -A <CLUSTER_USERNAME>@<LOGIN_HOST>`, then `ssh <COMPUTE_NODE>`. Agent forwarding is enabled by default in SUNK. While you're connected, root and sudo users on the shared login pod could use your forwarded agent; forward it only to the login host, and consider `ssh-add -c` to confirm each use.
- **Expiry:** an open session keeps running after its certificate expires (OpenSSH checks certificates only at login). New logins need a new certificate.
- **sudo:** unchanged; users in your nsscache sudo groups keep sudo.

## Rotating the CA
1. Append the new CA public key as a new line **below** the current one, validate the file (step 1), and update the ConfigMap:
   ```bash
   kubectl create configmap ssh-user-ca -n <SLURM_NAMESPACE> --from-file=user_ca.pub=user_ca.pub \
     --dry-run=client -o yaml | kubectl apply -f -
   ```
2. Wait for the change to reach the pods. No restart is needed; the kubelet refreshes mounted ConfigMaps on its sync period, typically within 2 minutes (20 seconds to 1.5 minutes in testing), with no guaranteed deadline. Confirm on the login pod and a compute pod before relying on it:
   ```bash
   kubectl exec -n <SLURM_NAMESPACE> <LOGIN_POD> -c sshd -- cat /etc/ssh/trusted-user-ca/user_ca.pub
   ```
3. Move users to certificates from the new CA.
4. Remove the old CA line the same way. New logins with its certificates are rejected once the update reaches each pod; check the file on the pods as in step 2.

## Revoking access
None of these end sessions that are already open; they only stop **new** logins. To cut someone off completely, also end their sessions and jobs (for example `pkill -u <CLUSTER_USERNAME>` on the login and compute pods, and `scancel -u <CLUSTER_USERNAME>`).
- **Short certificate lifetimes** are the main control: an issued certificate can't be withdrawn on its own, so keep lifetimes short (hours, not weeks) and stop issuing to the user in the CA.
- **Remove the user from the SCIM groups** that your nsscache configuration syncs. Their account disappears from the pods after the next nsscache sync, not immediately, and only if those groups decide who gets an account. Confirm with `getent passwd <CLUSTER_USERNAME>` on the pods. (Not exercised in the tests below.)
- **A compromised CA:** remove its line from the ConfigMap. New logins with certificates it signed are rejected once the update reaches each pod (typically within 2 minutes, no guaranteed deadline); confirm the file on the pods.
- Per-certificate revocation lists (sshd `RevokedKeys`) are not configured by this reference.

## Rolling back
Run `helm upgrade` with your values and the same `--version <CHART_VERSION>`, **without** the overlay, then delete the login pods (compute pods restart on their own). sshd returns to its defaults, `sshkey.cache` comes back, and Console keys and `~/.ssh/authorized_keys` work again. Delete the ConfigMap only **after** no pod mounts it any more.

## Troubleshooting
| Symptom | Likely cause | Fix |
|---|---|---|
| Every certificate is rejected (`Permission denied (publickey)`), nothing obvious in the sshd log | An invalid line **above** the CA in `user_ca.pub`, or the `<CA_PUBLIC_KEY>` placeholder left in the ConfigMap | Validate every line (step 1) and fix the ConfigMap |
| `Certificate invalid: name is not a listed principal` | The certificate's principal isn't the cluster username | Issue certificates for the SCIM username (for example `jdoe+cw1234`), not the email |
| `Certificate invalid: expired`, or not yet valid | Expired certificate or clock skew | Issue a new certificate; backdate the start a few minutes (`-V -5m:...`) |
| Certificate rejected, no `Certificate invalid` line | Signed by a CA that isn't in `user_ca.pub` | Check `ssh-keygen -L -f <cert>` "Signing CA" against the CA fingerprints in the ConfigMap |
| Login pod stuck in `Init`, event `FailedMount ... configmap "ssh-user-ca" not found` | ConfigMap missing or in the wrong namespace. **No one can log in** | Create the ConfigMap in the SlurmCluster namespace; the pod starts within about 20 seconds |
| Standing keys still work after the upgrade | The pod hasn't restarted (login pods on 8.x need a manual delete) | Delete the login pod; check `sshd -T` |
| Certificates work on login but not on compute | Compute pods have no CA mount (for example your own `compute.volumes` list replaced the overlay's) | Add the `ssh-user-ca` volume and mount to your compute lists |
| `helm upgrade` fails: `maps ... must be of type string` | List form of `maps` on chart 8.x | Use `maps: "passwd,shadow,group"` on 8.x (list form only on 7.x) |
| sshd log: `AuthorizedKeysCommand /usr/local/share/nsscache-authorized-keys-command.py <user> failed, status 2` | Expected: SUNK still runs its nsscache key lookup, which finds no key cache | Harmless; sshd continues with certificate authentication |
| Multi-node jobs fail to start their remote processes (`Permission denied (publickey)` from inside a job) | The job's launcher uses SSH between compute nodes | Launch with `srun` / Slurm-native launchers instead of SSH (see [Before you start](#before-you-start)) |
| `ssh` from login to compute is rejected | No agent forwarding, or the agent doesn't hold the certificate | Use ProxyJump from your workstation (`ssh -J`), or `ssh-add` the key and connect with `ssh -A` |

## Test results
CKS cluster, SUNK 8.3.0, a test CA created with `ssh-keygen`, SCIM users through nsscache.

| Case | Login | Compute |
|---|---|---|
| Console/SCIM key | REJECTED | - |
| Standing key in `~/.ssh/authorized_keys` | REJECTED | REJECTED |
| Valid certificate (correct principal, 1 hour) | ACCEPTED | ACCEPTED |
| Expired certificate | REJECTED (`Certificate invalid: expired`) | REJECTED |
| Certificate for a different principal | REJECTED (`name is not a listed principal`) | - |
| Certificate from an untrusted CA | REJECTED | REJECTED |
| Second CA added to the ConfigMap, no restart | ACCEPTED after about 20 s | CA file updated |
| Second CA removed again | REJECTED after about 1 minute | CA file updated |
| Login → compute with an agent-forwarded certificate | ACCEPTED | - |
| Workstation → compute with ProxyJump (`~/.ssh/config` entries, or `ssh -J` with the certificate in the agent) | - | ACCEPTED |
| `sudo`, `scp`, `sftp`, `rsync` with a certificate | WORK | - |
| Certificate expires during an open session | session continues; new login REJECTED | - |
| Invalid line **above** the CA in the file | ALL certificates REJECTED | - |
| Invalid line **below** the CA in the file | valid certificate ACCEPTED | - |
| ConfigMap missing when the login pod starts | login pod stuck in `Init` (FailedMount) until it's created | - |
| Roll back (overlay removed, login pod deleted) | Console and `authorized_keys` keys work again | - |

`sshd -T` before and after (login and compute were identical):
```text
# Before
pubkeyauthentication yes
passwordauthentication no
trustedusercakeys none
authorizedkeyscommand /usr/local/share/nsscache-authorized-keys-command.py
authorizedkeysfile .ssh/authorized_keys .ssh/authorized_keys2
/etc/nsscache: group.cache passwd.cache shadow.cache sshkey.cache

# After
pubkeyauthentication yes
passwordauthentication no
trustedusercakeys /etc/ssh/trusted-user-ca/user_ca.pub
authorizedkeyscommand /usr/local/share/nsscache-authorized-keys-command.py
authorizedkeysfile none
/etc/nsscache: group.cache passwd.cache shadow.cache
```

## Versions
| slurm chart | `nsscache...maps` | Login volumes | `login.sshdConfig` default | Login pods after upgrade | Status |
|---|---|---|---|---|---|
| 8.x | string `"passwd,shadow,group"` | `login.common.pod.volumes` / `volumeMounts` | empty | not restarted (`OnDelete`), delete by hand | tested on 8.3.0 |
| 7.x | list `[passwd, shadow, group]` | `login.volumes` / `login.volumeMounts` | string with `PasswordAuthentication no` and `AllowAgentForwarding yes` (restated in the overlay) | `RollingUpdate` | render-verified on 7.4.1, not deployed |

Always render the overlay against your exact chart version (`helm template` and `--dry-run=server`) before applying.

## Limitations
- **`srun` from a certificate session was not verified.** SSH certificates only change sshd; Slurm jobs use Slurm's own authentication (munge), not SSH. The test cluster's job steps failed for an unrelated reason, so an end-to-end job run from a certificate session wasn't captured.
- **slurm chart 7.x** values are render-verified only.
- **SUNK Self-Service** isn't covered: its controller manages the SlurmCluster's sshd config, nsscache config and login volumes, so these chart values don't apply there.
- **Host agents from CA vendors** that manage Linux users, groups or sudo don't run in SUNK pods and conflict with nsscache user provisioning; only the CA's certificates are used.
- **Customer-managed.** CoreWeave doesn't run or support the customer's CA or IdP.
- No personal `~/.ssh/authorized_keys`: interactive SSH between nodes must use the certificate through ProxyJump (preferred) or agent forwarding, and jobs that `ssh` between nodes must move to Slurm-native launch (see [Before you start](#before-you-start)).

## References
- OpenSSH [`sshd_config`: TrustedUserCAKeys](https://man.openbsd.org/sshd_config#TrustedUserCAKeys) and [AuthorizedKeysFile](https://man.openbsd.org/sshd_config#AuthorizedKeysFile)
- OpenSSH [`ssh-keygen`: CERTIFICATES](https://man.openbsd.org/ssh-keygen#CERTIFICATES)
- Kubernetes [Mounted ConfigMaps are updated automatically](https://kubernetes.io/docs/concepts/configuration/configmap/#mounted-configmaps-are-updated-automatically)
- This controls how users authenticate. To also limit who can reach port 22 (an IP allow-list, private access or a tailnet), combine it with a network-level restriction on the login Service.

## Values to fill in
| Placeholder | Where | What to put |
|---|---|---|
| `<CA_PUBLIC_KEY>` | `manifests/ssh-user-ca-configmap.yaml` | Your CA's public key, one per line |
| `<SLURM_NAMESPACE>` | commands | Namespace of your SlurmCluster (often `tenant-slurm`) |
| `<RELEASE>`, `<CHART_VERSION>` | `helm` commands | Your slurm release name and its installed chart version, from `helm list -n <SLURM_NAMESPACE>` |
| `<slurm chart>`, `<your values...>` | `helm` commands | Your slurm chart reference (for example `oci://sunk.cwcr.io/charts/slurm`) and all of your existing `-f` files |
| `<LOGIN_POD>`, `<COMPUTE_POD>`, `<LOGIN_HOST>`, `<COMPUTE_NODE>` | verify / usage | Login pod name, a compute (slurmd) pod name, login Service address or DNS name, a compute node hostname as resolvable from the login node |
| `<CLUSTER_USERNAME>` | certificates, ssh | The user's SCIM POSIX username, for example `jdoe+cw1234` |
| `<CA_PRIVATE_KEY>`, `<KEY_ID>` | test signing only | Your test CA key and a label that appears in sshd logs |
