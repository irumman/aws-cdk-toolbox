from __future__ import annotations

from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, field_validator, model_validator
from pydantic_settings import BaseSettings


class SubnetConfig(BaseModel):
    enabled: bool = False
    cidr_mask: int = 24


class VpcConfig(BaseModel):
    name: str = ""
    cidr: str = ""
    max_azs: int = 2
    # Number of NAT gateways for private subnet egress. 0 = none (no outbound internet from private subnets).
    # 1 = a single NAT shared by all private subnets in every AZ (cost-efficient). N = up to one per AZ.
    nat_gateways: int = 0
    public_subnet: SubnetConfig = SubnetConfig(enabled=True, cidr_mask=24)
    private_subnet: SubnetConfig = SubnetConfig(enabled=False, cidr_mask=24)


class SecurityGroupIngressRuleConfig(BaseModel):
    """Config for a single security group ingress rule."""

    from_port: int
    to_port: int
    protocol: str = "tcp"  # tcp, udp, icmp
    cidr: str  # e.g. "10.0.0.0/8" or "0.0.0.0/0"
    description: str | None = None


class SecurityGroupConfig(BaseModel):
    """Config for a security group (name, description, and ingress rules)."""

    name: str
    description: str | None = None
    ingress_rules: list[SecurityGroupIngressRuleConfig] = []


class ApplicationLoadBalancerConfig(BaseModel):
    enabled: bool = False


class LoadBalancerConfig(BaseModel):
    application: ApplicationLoadBalancerConfig = ApplicationLoadBalancerConfig()


class EksNodeGroupConfig(BaseModel):
    """Managed node group placed in public or private subnets of the VPC stack."""

    name: str
    instance_type: str = "t3.medium"
    subnet_type: Literal["public", "private"] = "private"
    labels: dict[str, str] = {}
    min_size: int = 1
    max_size: int = 4
    desired_size: int = 2
    disk_size: int = 20

    @field_validator("labels", mode="before")
    @classmethod
    def _coerce_labels(cls, v: Any) -> Any:
        if v is None or v == []:
            return {}
        return v


class EksResourcesVpcConfig(BaseModel):
    """Maps to EKS cluster resourcesVpcConfig / `aws eks update-cluster-config --resources-vpc-config`."""

    endpoint_public_access: bool = True
    endpoint_private_access: bool = True
    public_access_cidrs: list[str] = []

    @model_validator(mode="after")
    def _at_least_one_endpoint(self) -> EksResourcesVpcConfig:
        if not self.endpoint_public_access and not self.endpoint_private_access:
            raise ValueError(
                "eks.resources_vpc_config: at least one of endpoint_public_access and "
                "endpoint_private_access must be true"
            )
        return self


class EksAccessEntryConfig(BaseModel):
    """Maps to EKS Access Entry + policy (fixes console/kubectl 'forbidden' for IAM principals)."""

    principal_arn: str
    """IAM user or role ARN, e.g. arn:aws:iam::ACCOUNT:role/AWSReservedSSO_MyAdmin_xxx (not STS session ARN)."""

    cluster_access_policy: Literal["view", "admin"] = "view"
    """view = AmazonEKSClusterViewPolicy; admin = AmazonEKSClusterAdminPolicy (cluster-wide)."""


class EksIamConfig(BaseModel):
    """Managed policy names attached to each EKS IAM role.

    Override in YAML to add extra policies or swap defaults without changing code.
    """

    cluster_role_policies: list[str] = [
        "AmazonEKSClusterPolicy",
        "AmazonEKSComputePolicy",
        "AmazonEKSBlockStoragePolicy",
        "AmazonEKSLoadBalancingPolicy",
        "AmazonEKSNetworkingPolicy",
    ]
    node_role_policies: list[str] = [
        "AmazonEKSWorkerNodeMinimalPolicy",
        "AmazonEC2ContainerRegistryPullOnly",
    ]


class EksLoggingConfig(BaseModel):
    """Control-plane log types to enable (each maps to a CloudWatch log group under /aws/eks/<cluster>/cluster)."""

    api: bool = False
    audit: bool = False
    authenticator: bool = False
    controller_manager: bool = False
    scheduler: bool = False

    def enabled_types(self) -> list[str]:
        """Return the list of enabled log-type strings expected by the EKS API."""
        mapping = {
            "api": self.api,
            "audit": self.audit,
            "authenticator": self.authenticator,
            "controllerManager": self.controller_manager,
            "scheduler": self.scheduler,
        }
        return [k for k, v in mapping.items() if v]


class EksConfig(BaseModel):
    enabled: bool = False
    name: str = ""
    auto_mode: bool = False
    kubernetes_version: str = "1.31"
    service_ipv4_cidr: str = ""
    iam: EksIamConfig = EksIamConfig()
    logging: EksLoggingConfig = EksLoggingConfig()
    node_groups: list[EksNodeGroupConfig] = []
    resources_vpc_config: EksResourcesVpcConfig = EksResourcesVpcConfig()
    access_entries: list[EksAccessEntryConfig] = []


class AppConfig(BaseSettings):
    tags: dict[str, str] = {}
    vpc: VpcConfig = VpcConfig()
    security_groups: list[SecurityGroupConfig] = []
    load_balancer: LoadBalancerConfig = LoadBalancerConfig()
    eks: EksConfig = EksConfig()

    model_config = {"env_nested_delimiter": "__"}

    @model_validator(mode="after")
    def _apply_name_defaults(self) -> AppConfig:
        """Derive vpc.name and eks.name from tags when not explicitly set.

        Pattern: <project>-<environment>  (e.g. "kaizen-data-stg")
        Both tags must be present for the default to apply; otherwise the name
        stays empty and the stack will raise an error if the name is required.
        """
        project = self.tags.get("project", "")
        environment = self.tags.get("environment", "")
        default_name = f"{project}-{environment}" if project and environment else ""

        if default_name:
            if not self.vpc.name:
                self.vpc.name = default_name
            if self.eks.enabled and not self.eks.name:
                self.eks.name = default_name

        return self


def load_config(env: str) -> AppConfig:
    config_path = Path(__file__).parent.parent / "config" / f"{env}.yaml"
    with open(config_path) as f:
        data: dict[str, Any] = yaml.safe_load(f) or {}
    return AppConfig(**data)
