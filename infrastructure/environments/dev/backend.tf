# Partial backend configuration. Values come from backend.hcl (not committed):
#   terraform init -backend-config=backend.hcl
# See backend.hcl.example. Backend blocks cannot reference variables.
terraform {
  backend "s3" {}
}
