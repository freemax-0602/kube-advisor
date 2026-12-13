variable "name" {
  type        = string
  description = "Compute instance name."
}

variable "hostname" {
  type        = string
  description = "VM hostname."
}

variable "zone" {
  type        = string
  description = "Availability zone of the subnet and VM."
}

variable "platform_id" {
  type        = string
  description = "Compute platform identifier."
}

variable "resources" {
  type        = object({ cores = number, memory_gb = number, core_fraction = number })
  description = "Number of vCPUs, RAM in GB and guaranteed vCPU percentage."
  validation {
    condition     = var.resources.cores >= 1 && floor(var.resources.cores) == var.resources.cores && var.resources.memory_gb > 0 && var.resources.core_fraction > 0 && var.resources.core_fraction <= 100
    error_message = "Supply positive cores and memory and a core fraction up to 100 percent."
  }
}

variable "boot_disk" {
  type        = object({ size_gb = number, type = string, image_id = string })
  description = "Boot disk size, disk type and pinned OS image ID."
  validation {
    condition     = var.boot_disk.size_gb > 0 && floor(var.boot_disk.size_gb) == var.boot_disk.size_gb && trimspace(var.boot_disk.image_id) != ""
    error_message = "Supply an integer disk size in GB and an image ID."
  }
}

variable "subnet_id" {
  type        = string
  description = "Subnet for the primary interface."
}

variable "private_ip" {
  type        = string
  description = "Fixed private IPv4 address."
  validation {
    condition     = can(cidrnetmask("${var.private_ip}/32"))
    error_message = "Supply a private interface address in IPv4 notation."
  }
}

variable "public_ip" {
  type        = object({ address = string })
  description = "Reserved static IPv4 allocation. Omit to create a private-only NIC."
  default     = null
  validation {
    condition     = var.public_ip == null ? true : can(cidrnetmask("${var.public_ip.address}/32"))
    error_message = "A public interface requires a reserved IPv4 address."
  }
}

variable "security_group_ids" {
  type        = list(string)
  description = "Security group IDs to attach to the primary interface."
  validation {
    condition     = length(var.security_group_ids) > 0
    error_message = "Provide at least one explicit security group."
  }
}

variable "admin_user" {
  type        = string
  description = "Linux administrator created by cloud-init."
  validation {
    condition     = can(regex("^[a-z_][a-z0-9_-]{0,30}$", var.admin_user)) && var.admin_user != "root"
    error_message = "Supply a valid non-root Linux username."
  }
}

variable "ssh_public_key" {
  type        = string
  description = "OpenSSH public key for the administrator."
  validation {
    condition     = can(regex("^(ssh-(ed25519|rsa)|ecdsa-sha2-nistp(256|384|521)|sk-(ssh-ed25519|ecdsa-sha2-nistp256)@openssh.com) [A-Za-z0-9+/]+={0,2}( [^\r\n]+)?$", trimspace(var.ssh_public_key)))
    error_message = "Supply one OpenSSH public key."
  }
}

variable "labels" {
  type        = map(string)
  description = "Instance labels."
  default     = {}
}
