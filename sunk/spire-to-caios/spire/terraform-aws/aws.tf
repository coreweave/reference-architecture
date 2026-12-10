locals {
  cks_oidc_issuer = replace(data.coreweave_cks_cluster.default.service_account_oidc_issuer_url, "https://", "")
}

resource "aws_iam_openid_connect_provider" "cks" {
  url            = "https://${local.cks_oidc_issuer}"
  client_id_list = [var.audience]
}

data "aws_iam_policy_document" "assume" {
  statement {
    sid     = "AllowSpireServerWebIdentity"
    effect  = "Allow"
    actions = ["sts:AssumeRoleWithWebIdentity"]

    principals {
      type        = "Federated"
      identifiers = [aws_iam_openid_connect_provider.cks.arn]
    }

    condition {
      test     = "StringEquals"
      variable = "${local.cks_oidc_issuer}:sub"
      values   = ["system:serviceaccount:${var.namespace}:${var.service_account}"]
    }

    condition {
      test     = "StringEquals"
      variable = "${local.cks_oidc_issuer}:aud"
      values   = [var.audience]
    }
  }
}

resource "aws_iam_role" "spire_server" {
  name               = var.role_name
  assume_role_policy = data.aws_iam_policy_document.assume.json
}

# https://github.com/spiffe/spire/blob/main/doc/plugin_server_keymanager_aws_kms.md#aws-kms-access
data "aws_iam_policy_document" "kms" {
  statement {
    sid    = "SpireKmsLifecycle"
    effect = "Allow"
    actions = [
      "kms:CreateAlias",
      "kms:CreateKey",
      "kms:DeleteAlias",
      "kms:ListAliases",
      "kms:ListKeys",
      "kms:TagResource",
      "kms:UpdateAlias",
    ]
    resources = ["*"]
  }

  statement {
    sid    = "SpireKmsKeyUse"
    effect = "Allow"
    actions = [
      "kms:DescribeKey",
      "kms:GetPublicKey",
      "kms:ScheduleKeyDeletion",
      "kms:Sign",
    ]
    resources = ["*"]

    condition {
      test     = "StringEquals"
      variable = "aws:ResourceTag/spire-server-td"
      values   = [var.trust_domain]
    }
  }

  statement {
    sid       = "SpireKmsTagDiscovery"
    effect    = "Allow"
    actions   = ["tag:GetResources"]
    resources = ["*"]
  }
}

resource "aws_iam_role_policy" "spire_server_kms" {
  name   = "${var.role_name}-kms"
  role   = aws_iam_role.spire_server.id
  policy = data.aws_iam_policy_document.kms.json
}
