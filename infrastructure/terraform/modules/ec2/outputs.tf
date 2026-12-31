output "instance_id" {
  value = aws_instance.this.id
}

output "private_ip" {
  value = aws_instance.this.private_ip
}

output "availability_zone" {
  value = aws_instance.this.availability_zone
}

output "ami_id" {
  value = aws_instance.this.ami
}

output "instance" {
  description = "Full instance object, for policy tests."
  value       = aws_instance.this
}
