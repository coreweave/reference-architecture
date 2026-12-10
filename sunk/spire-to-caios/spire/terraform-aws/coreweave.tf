locals {
  spire_oidc_issuer = "https://spire-oidc.${var.org_id}-${var.cluster_name}.coreweave.app"
}

data "coreweave_cks_cluster" "default" {
  id = var.cluster_id
}

resource "coreweave_workload_federation_oidc_config" "spire" {
  name        = "spire-${var.org_id}"
  description = "SPIRE OIDC issuer for SUNK workload identity"
  issuer_url  = local.spire_oidc_issuer
  audience    = "https://coreweave.com/iam"
}

resource "coreweave_object_storage_organization_access_policy" "sunk_spire_oidc" {
  name = "sunk-spire-oidc"

  statements = [
    {
      name      = "allow-oidc-key-creation"
      effect    = "Allow"
      actions   = ["cwobject:CreateAccessKeyOIDC"]
      resources = ["*"]
      principals = [
        "role/${local.spire_oidc_issuer}:spiffe://coreweave.com/${var.org_id}/sunk/${var.user_id}"
      ]
    },
    {
      name      = "allow-bucket-rw"
      effect    = "Allow"
      actions   = ["s3:Get*", "s3:List*", "s3:Put*", "s3:DeleteObject"]
      resources = ["${var.caios_bucket}", "${var.caios_bucket}/*"]
      principals = [
        "role/${local.spire_oidc_issuer}:spiffe://coreweave.com/${var.org_id}/sunk/${var.user_id}"
      ]
    }
  ]
}


resource "coreweave_container_registry_access_configuration" "sunk-sync" {
  namespace = var.registry_namespace
  policy_sets = {
    org = {
      identity_selector = "COREWEAVE"
      rules = {
        cw-pull-push = {
          expression = <<-CEL
            identity["org_id"] == ${jsonencode(var.org_id)} &&
            (
              "read_registry_content" in identity["roles"] &&
              "write_registry_content" in identity["roles"]
            ) &&
            request["type"] == "repository" &&
            request["action"] in ["pull", "push"]
          CEL
        }
      }
    }
    anon = {
      identity_selector = "ANONYMOUS"
      rules = {
        anon-pull = {
          expression = <<-CEL
            request["type"] == "repository" &&
            request["repository"] in [
              "library/spiffe-helper-dist",
              "library/sunk-sync"
            ] &&
            request["action"] == "pull"
          CEL
        }
      }
    }
    authn = {
      identity_selector = "ANY_AUTHENTICATED"
      rules = {
        authn-pull = {
          expression = <<-CEL
            request["type"] == "repository" &&
            request["repository"] in [
              "library/spiffe-helper-dist",
              "library/sunk-sync"
            ] &&
            request["action"] == "pull"
          CEL
        }
      }
    }
  }

  timeouts = {
    create = "30m"
    update = "30m"
  }
}
