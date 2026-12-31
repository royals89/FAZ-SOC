variable "name_prefix" {
  type = string
}

variable "availability_zone" {
  type = string
}

variable "kms_key_arn" {
  type = string
}

variable "volumes" {
  description = "Data volumes keyed by purpose (e.g. spool, appdata). mount_point is consumed by the host bootstrap."
  type = map(object({
    size_gb     = number
    mount_point = string
    iops        = optional(number, 3000)
    throughput  = optional(number, 125)
  }))
}

variable "tags" {
  type    = map(string)
  default = {}
}
