## Goal
Limit who can reach SSH on SUNK login nodes. By default customers often expose the login Service with a public IP, which puts port 22 on the internet. This reference covers three ways to restrict it (A and B were tested end to end):

- **Option A, allow-list:** keep the public IP but only accept SSH from listed client CIDRs (`loadBalancerSourceRanges`).
- **Option B, Tailscale:** no public IP. The Tailscale Kubernetes operator puts each login Service on the customer's tailnet, and tailnet policy decides who can reach it.
- **Option C, private Service:** no public IP. Users reach the login node over a network routed to the cluster's VPC (Direct Connect, a connected VPC or a VPN).

This controls network reachability only; sshd still authenticates users (SCIM-provisioned keys).

| | Option A: allow-list | Option B: Tailscale | Option C: private (DX / VPC / VPN) |
|---|---|---|---|
| Who can connect | Clients whose source IP is in the list | Devices on the customer's tailnet, per its policy | Clients on a network routed to the cluster's VPC |
| Public IP | Yes | No | No |
| Customer runs | Nothing extra; needs stable egress IPs | A tailnet and the Tailscale operator | Direct Connect, a VPC connection or a VPN |
| SUNK version | slurm chart v8.3.0+ | any | any |
| Tested here | Yes | Yes | No |

Tested with: SUNK operator and slurm chart 8.3.0, CKS (Kubernetes 1.37), Tailscale operator chart 1.106.6.

## Pre-Reqs
- A CKS cluster with SUNK installed and users provisioned through SCIM (each user has an SSH key on their CoreWeave profile).
- Your existing slurm values files. The overlays in `slurm-values/` only set the login Service and must be passed **last**, together with all of your other `-f` files (see Pitfalls).
- Option B: admin rights on the tailnet (Owner, Admin or Network admin).
- Option C: Direct Connect, a VPC connection or a VPN into the cluster's VPC.

## Option A: allow-list on a public Service

### Setup
1. Find the source IP that SSH actually comes from (see [Finding the client IP](#finding-the-client-ip)).
2. In `slurm-values/allowlist.yaml`, replace `<CLIENT_EGRESS_CIDR_1>` / `<CLIENT_EGRESS_CIDR_2>` with your CIDRs (add or remove lines as needed).
3. Apply:
   ```bash
   helm upgrade slurm <slurm chart> -n tenant-slurm -f <your values...> -f slurm-values/allowlist.yaml
   ```
   The operator updates the login Service in place; login pods don't restart.

### Verify
```bash
kubectl get svc -n tenant-slurm -o custom-columns='NAME:.metadata.name,IP:.status.loadBalancer.ingress[0].ip,RANGES:.spec.loadBalancerSourceRanges' | grep login
ssh <user>@<login-ip>                 # from an allowed address: works
nc -vz -w 5 <login-ip> 22             # from any other address: times out (not "connection refused")
```

### Finding the client IP
Use the address the login node sees, not `curl ifconfig.me`. Behind a secure web gateway or ZTNA client (for example Netskope or Zscaler), web traffic and SSH can leave from **different** egress IPs, so the `ifconfig.me` address may not match and SSH will hang.

Reliable method: during initial setup (while the Service is still open), SSH in and run
```bash
echo $SSH_CONNECTION    # first field is the client IP as seen by the login node
```
Then list that IP. Proxy egress IPs are shared with other tenants of the proxy and can change; for users behind one, prefer the customer's dedicated egress IPs, or use Option B.

## Option B: Tailscale

Steps 1–3 set up the Tailscale operator on CKS. They summarize [Deploy the Tailscale Kubernetes Operator](https://docs.coreweave.com/products/cks/auth-access/tailscale-operator) as tested here; follow that doc if anything differs, or for Terraform and troubleshooting. If the operator is already installed in the cluster, skip to step 4.

### 1. Tailnet policy
Merge the entries from `tailscale/policy.hujson` into the existing tailnet policy (Access controls). Keep `100.64.0.0/13` as is; it's the required value, not an example. A tailnet has one policy file; these entries only add tags and a `nodeAttrs` rule scoped to the new tags, so existing devices and rules are unaffected.

Users also need a grant that lets them reach `tag:k8s` on TCP 22. The default allow-all grant already does; if your tailnet restricts access, add a grant for the users or groups who should SSH in.

`disable-linux-cgnat-drop-rule` and `ipPool` are both required on CKS (CKS uses `100.124.0.0/18` internally). The drop-rule change removes Tailscale's spoofed-CGNAT protection, but only on devices tagged `tag:k8s` / `tag:k8s-operator`.

### 2. Trust credential (workload identity, no client secret)
In the Tailscale admin console: **Settings > Trust credentials > Create > OpenID Connect**.

| Field | Value |
|---|---|
| Issuer | Custom issuer: `https://oidc.cks.coreweave.com/id/<CLUSTER_ID>` (`kubectl get --raw /.well-known/openid-configuration \| jq -r .issuer`) |
| Subject | `system:serviceaccount:tailscale:operator` |
| Audience | leave blank (Tailscale generates `api.tailscale.com/<CLIENT_ID>`) |
| Scopes | Write on **General > Services**, **Devices > Core**, **Keys > Auth Keys**, each with tag `tag:k8s-operator` |

Copy the Client ID. It isn't a secret.

### 3. Install the operator
```bash
TS_CLIENT_ID=<client id> ./tailscale/install-operator.sh
```
Check that the `operator` pod is Running and a `tailscale-operator` device (tag `tag:k8s-operator`) appears in the tailnet.

### 4. Expose the login Service
```bash
helm upgrade slurm <slurm chart> -n tenant-slurm -f <your values...> -f slurm-values/tailscale.yaml
```
The operator creates one proxy pod per login Service in the `tailscale` namespace and one tailnet device per Service, for example `slurm-login-slurm-users` for a group login pod, or `slurm-login-jdoe-cw1234` for user `jdoe+cw1234` with per-user login pods (per-user naming was not part of this test). In testing, SSH worked about 10 seconds after the operator was installed.

### Verify (from a device on the tailnet)
```bash
kubectl get pods -n tailscale
tailscale status | grep slurm-login
ssh <user>@slurm-login-<group-or-user>
```

### Optional: restrict who can reach SSH
With Tailscale's default allow-all grant, any device on the tailnet can reach the login nodes. To limit SSH to specific people, replace allow-all with scoped grants (`tailscale/policy-restricted.hujson`):

```json
"groups": {
	"group:sunk-ssh": ["<USER_EMAIL>"],
},
"grants": [
	{"src": ["group:sunk-ssh"],     "dst": ["tag:k8s"],        "ip": ["tcp:22"]},
	// Keep these if you remove allow-all:
	{"src": ["autogroup:member"],   "dst": ["tag:coreweave"],  "ip": ["*"]},  // CKS managed Tailscale API proxy (kubectl)
	{"src": ["autogroup:member"],   "dst": ["autogroup:self"], "ip": ["*"]},  // users' own devices
],
```

- `group:sunk-ssh` is a Tailscale group and controls who can **reach** port 22. Users still need to be in the SUNK/SCIM login group and have an SSH key to **log in**; the two lists are managed separately.
- Without the `tag:coreweave` rule, removing allow-all breaks `kubectl` through the CKS managed Tailscale API proxy.
- Tested result: members of the group can SSH; for anyone else the login device doesn't appear in `tailscale status`, its name doesn't resolve and TCP 22 times out. Other ports to the login device are blocked as well, and `kubectl` keeps working.

## Option C: private Service (Direct Connect, VPC or VPN)
Not tested end to end in this reference: the test cluster had no Direct Connect or VPC connection.

### Setup
1. Don't set the `service.beta.kubernetes.io/coreweave-load-balancer-type: public` annotation. Private is the CKS default, so no overlay is needed; if your values set it, remove it and run `helm upgrade` with your full values stack. The operator removes the annotation from the live Service.
2. Route the client network to the cluster's VPC (Direct Connect, VPC connection or VPN).

### Verify
```bash
# The login Service should get a private (RFC 1918) address, not a public one.
kubectl get svc -n tenant-slurm -o custom-columns='NAME:.metadata.name,IP:.status.loadBalancer.ingress[0].ip' | grep login
ssh <user>@<private-login-ip>          # from a host on the connected network
```

### Admin fallback: port forwarding (tested)
Anyone with Kubernetes access can reach a private login node without network routing:
```bash
kubectl port-forward -n tenant-slurm svc/<login-service> 2222:22
ssh -p 2222 <user>@localhost
```

## Switching between options
Swap the overlay and run `helm upgrade` again. SUNK tracks the annotations it manages (`sunk.coreweave.com/managed-service-annotations`) and removes them from the live Service when they disappear from values:
- Tailscale -> allow-list: the operator deletes the proxy pod and removes the device from the tailnet. The operator can stay installed.
- Public -> Tailscale: the public IP is released **immediately**, even if the operator isn't installed yet.

## Pitfalls
- **Install and verify the operator before applying `tailscale.yaml`.** Otherwise users lose public SSH and only have `kubectl port-forward`. The CKS managed Tailscale integration for the Kubernetes API does not expose Services.
- **Always pass your full values stack.** Running `helm upgrade` with only the base file and an overlay silently drops anything else (compute NodeSets, SCIM URL), and can grow PVCs to the base size, which can't be undone.
- **An invalid CIDR blocks login Service updates.** Kubernetes rejects the Service and the SUNK operator reports a reconcile error until it's fixed. Helm does not validate the list.
- **The allow-list doesn't apply inside the cluster.** Pods in the same cluster can still reach the login IP; the list only filters external clients.
- **Customer-run.** CoreWeave doesn't run or support the customer's tailnet or the Tailscale operator.

## References
- [Restrict access by source IP](https://docs.coreweave.com/products/networking/ingress-service/expose-service-dns#restrict-access-by-source-ip)
- [Deploy the Tailscale Kubernetes Operator on CKS](https://docs.coreweave.com/products/cks/auth-access/tailscale-operator)
- [Expose SSH access for SUNK login nodes](https://docs.coreweave.com/products/sunk/deploy_sunk/configure-slurm-individual-login#expose-ssh-access)

## Values to fill in
| Placeholder | Where | What to put |
|---|---|---|
| `<CLIENT_EGRESS_CIDR_1>`, `<CLIENT_EGRESS_CIDR_2>` | `slurm-values/allowlist.yaml` | Client source CIDRs allowed to SSH (Option A). Find them with `echo $SSH_CONNECTION` on the login node |
| `<USER_EMAIL>` | `tailscale/policy-restricted.hujson` (optional) | Tailnet users allowed to reach SSH on the login nodes |
| `<CLUSTER_ID>` | Trust credential issuer | From `kubectl get --raw /.well-known/openid-configuration \| jq -r .issuer` |
| `TS_CLIENT_ID` | `tailscale/install-operator.sh` | Client ID of the Tailscale trust credential |
| `<slurm chart>`, `<your values...>` | `helm upgrade` commands | Your slurm chart reference and all of your existing `-f` files |
| `<user>`, `<login-ip>`, `<private-login-ip>`, `<login-service>`, `slurm-login-<group-or-user>` | Verify steps | Your SCIM username, the login Service IP, the tailnet device name |
