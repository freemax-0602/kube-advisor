variable "network_name" {
  type        = string
  description = "VPC network name."
}

variable "subnet_name" {
  type        = string
  description = "Zonal subnet name."
}

variable "zone" {
  type        = string
  description = "Availability zone for the subnet."
}

variable "subnet_cidr" {
  type        = string
  description = "Canonical IPv4 subnet prefix."
  validation {
    condition = try(
      cidrnetmask(var.subnet_cidr) != "" && cidrhost(var.subnet_cidr, 0) == split("/", var.subnet_cidr)[0] &&
      tonumber(split("/", var.subnet_cidr)[1]) >= 16 && tonumber(split("/", var.subnet_cidr)[1]) <= 28 &&
      anytrue([for block in ["10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"] :
        cidrhost("${split("/", var.subnet_cidr)[0]}/${split("/", block)[1]}", 0) == cidrhost(block, 0)
      ]), false
    )
    error_message = "Supply a canonical RFC 1918 IPv4 subnet CIDR with a prefix between /16 and /28."
  }
}

variable "labels" {
  type        = map(string)
  description = "Labels for network resources."
  default     = {}
}
