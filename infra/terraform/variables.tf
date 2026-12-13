variable "cloud_id" {
  type        = string
  description = "Target cloud ID."
}

variable "folder_id" {
  type        = string
  description = "Target folder ID."
}

variable "zone" {
  type        = string
  description = "Pilot VM, subnet and address availability zone."
  default     = "ru-central1-d"
}

variable "image_id" {
  type        = string
  description = "Pinned Debian 12 x86_64 image ID from standard-images."
}

variable "admin_user" {
  type        = string
  description = "Linux account for SSH and Ansible."
  default     = "ansible"
}

variable "ssh_public_key" {
  type        = string
  description = "One OpenSSH public key for the administrator."
}

variable "address_plan" {
  type        = object({ subnet = string, vpn = string, pods = string, services = string })
  description = "Disjoint canonical IPv4 networks shared with WireGuard, Calico and kubeadm."
  default = {
    subnet   = "10.100.10.0/24"
    vpn      = "10.200.20.0/24"
    pods     = "10.244.0.0/16"
    services = "10.96.0.0/16"
  }

  validation {
    condition = try(alltrue([
      for cidr in values(var.address_plan) :
      cidrnetmask(cidr) != "" && split("/", cidr)[0] == cidrhost(cidr, 0)
    ]) && tonumber(split("/", var.address_plan.subnet)[1]) <= 27, false)
    error_message = "Use canonical IPv4 CIDRs. The subnet must accommodate host offsets 10, 11 and 20."
  }

  validation {
    # Two prefixes overlap when either network address lies in the other prefix.
    condition = try(alltrue(flatten([
      for name, net in var.address_plan : [
        for other_name, other in var.address_plan : name == other_name ||
        cidrhost("${split("/", net)[0]}/${split("/", other)[1]}", 0) != cidrhost(other, 0)
      ]
    ])), false)
    error_message = "Subnet, VPN, Pod and Service CIDRs must be pairwise disjoint."
  }
}

variable "bootstrap_ssh_enabled" {
  type        = bool
  description = "Allow trusted external SSH to infra-01 during bootstrap."
  default     = false
}

variable "trusted_ssh_cidr" {
  type        = string
  description = "Trusted IPv4 network for external bootstrap SSH."
  default     = null
  validation {
    condition = var.trusted_ssh_cidr == null ? !var.bootstrap_ssh_enabled : try(
      cidrnetmask(var.trusted_ssh_cidr) != "" && tonumber(split("/", var.trusted_ssh_cidr)[1]) > 0 &&
      split("/", var.trusted_ssh_cidr)[0] == cidrhost(var.trusted_ssh_cidr, 0), false
    )
    error_message = "Bootstrap SSH requires a trusted canonical IPv4 CIDR narrower than /0."
  }
}

variable "wireguard_peer_cidrs" {
  type        = set(string)
  description = "Allowed public source IPv4 prefixes for WireGuard handshake traffic."
  default     = []
  validation {
    condition = alltrue([for cidr in var.wireguard_peer_cidrs : try(
      cidrnetmask(cidr) != "" && tonumber(split("/", cidr)[1]) > 0 && split("/", cidr)[0] == cidrhost(cidr, 0), false
    )])
    error_message = "Specify canonical peer IPv4 prefixes narrower than /0."
  }
}
