# Both entry points manage the same Pilot state for a given CLI workspace.
terraform {
  backend "local" {
    path          = "environments/pilot/terraform.tfstate"
    workspace_dir = "environments/pilot/terraform.tfstate.d"
  }
}
