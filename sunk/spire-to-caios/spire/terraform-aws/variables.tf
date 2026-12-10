variable "org_id" {
  description = "The 6 character CoreWeave org ID"
  type        = string
}

variable "cluster_name" {
  description = "The CoreWeave cluster name"
  type        = string
}

variable "cluster_id" {
  description = "The CoreWeave cluster ID, e.g. 3f393060-f8dd-4833-96b7-756e37c43223"
  type        = string
}

variable "user_id" {
  description = "The CoreWeave user ID to write the OIDC policy for, e.g. urgMrgtrjxn3DQ3M6r4zE. Can be found with `cwic auth whoami`"
  type        = string
}

variable "caios_bucket" {
  description = "CAIOS bucket name to give access to the sunk user."
  type        = string
}

variable "audience" {
  description = "Audience the federating pod's projected ServiceAccount token is minted for. Must match the projected token; AWS STS uses sts.amazonaws.com."
  type        = string
  default     = "sts.amazonaws.com"
}

variable "namespace" {
  description = "Namespace of the ServiceAccount that assumes this role (the SPIRE server)."
  type        = string
  default     = "spire"
}

variable "service_account" {
  description = "Name of the ServiceAccount that assumes this role (the SPIRE server)."
  type        = string
  default     = "spire-server"
}

variable "role_name" {
  description = "Name of the IAM role the SPIRE server assumes."
  type        = string
  default     = "sunk-spire-server"
}

variable "aws_region" {
  description = "AWS region for the OIDC provider, IAM role and KMS keys."
  type        = string
}

variable "aws_profile" {
  description = "AWS shared-config profile the provider uses. Empty string uses the default credential chain (AWS_PROFILE / env / instance role)."
  type        = string
  default     = ""
}

variable "trust_domain" {
  description = "SPIRE trust domain; confines the role's KMS key use to keys tagged spire-server-td=<value>."
  type        = string
  default     = "coreweave.com"
}

variable "registry_namespace" {
  description = "CoreWeave container registry namespace to store Spire helper images."
  type        = string
}
