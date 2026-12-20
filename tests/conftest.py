def pytest_addoption(parser):
    parser.addoption(
        "--run-live-integration",
        action="store_true",
        default=False,
        help="Run the operator's isolated PostgreSQL + RabbitMQ test.",
    )
