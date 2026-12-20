terraform {
  required_version = "~> 1.17.0"

  required_providers {
    yandex = {
      source  = "yandex-cloud/yandex"
      version = "= 0.264.0"
    }
  }
}
