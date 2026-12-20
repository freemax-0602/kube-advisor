output "security_group_ids" {
  description = "Security group ID by role."
  value       = { for role, sg in yandex_vpc_security_group.role : role => sg.id }
}
