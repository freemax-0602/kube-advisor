terraform {
  required_version = ">= 1.9, < 2.0"
  required_providers {
    yandex = {
      source  = "yandex-cloud/yandex"
      version = ">= 0.264.0, < 1.0"
    }
  }
}
