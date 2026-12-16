# import torch

# print("PyTorch:", torch.__version__)
# print("CUDA RuntimeL", torch.version.cuda)
# print("CUDA available:", torch.cuda.is_available())

# if torch.cuda.is_available():

#     print("GPU:", torch.cuda.get_device_name(0))
#     print("Compute Capability:", torch.cuda.get_device_capability(0))
#     print("BF16 supported:", torch.cuda.is_bf16_supported())

#     a = torch.rand((4096, 4096), device="cuda")
#     b = torch.rand((4096, 4096), device="cuda")

#     c = a @ b

#     torch.cuda.synchronize()

#     print("Tensor device:", c.device)
#     print("GPU computation: OK")