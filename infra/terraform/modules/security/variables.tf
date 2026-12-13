variable "network_id" {
  type        = string
  description = "ID shared by the role security groups."
}

variable "name_prefix" {
  type        = string
  description = "Environment prefix for security group names."
}

variable "labels" {
  type        = map(string)
  description = "Shared resource labels."
  default     = {}
}

variable "policies" {
  type = map(object({
    ingress = map(object({ protocol = string, port = number, cidrs = list(string) }))
    egress  = map(object({ protocol = string, port = number, cidrs = list(string) }))
  }))
  description = "Role policies keyed by role and stable, descriptive rule names."
  validation {
    condition = alltrue(flatten([
      for policy in values(var.policies) : [
        for rule in concat(values(policy.ingress), values(policy.egress)) :
        contains(["TCP", "UDP"], rule.protocol) && rule.port == floor(rule.port) &&
        rule.port >= 1 && rule.port <= 65535 && length(rule.cidrs) > 0 &&
        alltrue([for cidr in rule.cidrs : can(cidrnetmask(cidr))])
      ]
    ]))
    error_message = "Rules require TCP or UDP, an integer port from 1 to 65535 and at least one IPv4 CIDR."
  }
}
