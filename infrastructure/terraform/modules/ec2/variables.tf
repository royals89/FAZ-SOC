variable "name" {
  type = string
}

variable "instance_type" {
  type = string
}

variable "ami_id" {
  description = "Explicit AMI ID. When null, the current Canonical Ubuntu 24.04 LTS amd64 AMI is resolved from the public SSM parameter."
  type        = string
  default     = null
}

variable "subnet_id" {
  type = string
}

variable "security_group_ids" {
  type = list(string)
}

variable "instance_profile_name" {
  type = string
}

variable "ebs_kms_key_arn" {
  type = string
}

variable "root_volume_gb" {
  type    = number
  default = 100
}

variable "data_volume_ids" {
  description = "Map of purpose to EBS volume ID to attach."
  type        = map(string)
  default     = {}
}

variable "user_data" {
  description = "Rendered cloud-init / shell bootstrap."
  type        = string
  default     = null
}

variable "tags" {
  type    = map(string)
  default = {}
}
