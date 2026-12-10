## Goal
Provide a way for sunk jobs to authenticate to CAIOS buckets using short lived tokens scoped to the POSIX user running the job or in the login pod. Reach out to CW support for assistance with this and access to the images.

## Architecture
```mermaid
flowchart LR
    kms("KMS")

    subgraph cluster["CKS Cluster"]
        server("Spire Server")

        subgraph node["CKS Node"]
            agent("Spire Agent")
            pod("Slurm Pod")
        end
    end

    caios("CAIOS")

    kms <--> server
    server <--> agent
    agent <--> pod
    pod <--> caios
```

## Pre-Reqs
- `pod-identity-webhook` helm chart installed from https://charts.core-services.ingress.coreweave.com
- An AWS profile you can use for the KMS.
- Traefik for traffic routing. 
- Cert manager and a ClusterIssuer.
- Helper images access. Reach out to CW support.

## Setup
Go through the files and make sure that anything denoted with `${}` is replaced with values specific to you first. Also set up your `terraform.tfvars`.

### Spire
The Spire server is what we use to confirm that "yes, this posix id, in this namespace, ran these commands/jobs", then get a signed token from the KMS to provide to the caller.

1. `terraform-aws/`: Set up resources so Spire is able to create and sign the JWTs using AWS KMS; and so that CoreWeave object storage trusts those keys.
2. `csi/`: Create a Spire csi driver to expose the socket created by the Spire daemonset to the Slurm pods.
3. `oidc/`: Expose the Spire JWKS for CW to validate tokens against
4. `sunk-sync/`: Reads your users off the CW scim server to pre-provision them in Spire
5. `tornjak/`: Optional frontend, helpful for initial setup and understanding the moving parts; but I don't recommend keeping this going indefinitely. Keep on a private LB or access with a `kubectl port-forward`.
6. `aws-token.yaml`: Patch the service account token for AWS access into the Spire pods
7. `node-alias.yaml`: Add the node definitions to the Spire server
8. `spire-*.conf`: Configure the Spire server and agent settings.

### Sunk
Next we need to tell Sunk how to access and use tokens from Spire.
1. `cw-identity-conf.yaml`: Set up the AWS profile to use our `cwic` helper to do the token exchange with Spire.
2. `slurm.yaml` Minimal changes needed to your slurm values file.
  - Configure volumes and mounts:
    - Mount the spire csi, and cw-identity files.
    - Mount the spiffe helper dist for the helper binaries.
  - `s6.cw-identity-install`: Configure your users to use our mounted AWS profile
  - `s6.cw-identity-enroot-mounts` Do the same so that enroot jobs can use tokens
  - `s6.cw-identity-path`: Use a branch of cwic configured for the token exchange
  - `nodes.spire`: Make the spire helper binaries available for compute pods as well.

## Usage
- By default auth to CoreWeave buckets will #JustWork due to the default profile in the configmap and the s6 script setting the env vars.
