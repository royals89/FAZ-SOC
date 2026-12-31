variable "name_prefix" {
  type = string
}

variable "repositories" {
  description = "Repository short names (one per container image)."
  type        = set(string)
}

variable "kms_key_arn" {
  type = string
}

variable "keep_image_count" {
  description = "Number of most recent images kept per repository."
  type        = number
  default     = 20
}

variable "tags" {
  type    = map(string)
  default = {}
}
