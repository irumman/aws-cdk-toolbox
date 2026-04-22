import aws_cdk as cdk
from aws_cdk import Tags, aws_ec2 as ec2, aws_eks as eks
from aws_cdk.lambda_layer_kubectl_v35 import KubectlV35Layer
from constructs import Construct, IConstruct

from src.config import AppConfig, EksResourcesVpcConfig
from src.stacks.iam_roles import EksIamRoles


def _endpoint_access_from_config(cfg: EksResourcesVpcConfig) -> eks.EndpointAccess:
    """Map resources_vpc_config to eks.EndpointAccess (see aws_eks.EndpointAccess)."""
    pub = cfg.endpoint_public_access
    priv = cfg.endpoint_private_access
    if pub and priv:
        base = eks.EndpointAccess.PUBLIC_AND_PRIVATE
    elif priv and not pub:
        base = eks.EndpointAccess.PRIVATE
    else:
        base = eks.EndpointAccess.PUBLIC

    if pub and cfg.public_access_cidrs:
        return base.only_from(*cfg.public_access_cidrs)
    return base


def _find_cfn_cluster(root: IConstruct) -> eks.CfnCluster | None:
    """Locate the L1 AWS::EKS::Cluster under the EKS L2 construct tree (nested stacks)."""

    def walk(node: IConstruct) -> eks.CfnCluster | None:
        for child in node.node.children:
            if isinstance(child, eks.CfnCluster):
                return child
            found = walk(child)
            if found is not None:
                return found
        return None

    return walk(root)


def _subnets_from_ids(
    scope: Construct,
    id_prefix: str,
    count: int,
    subnet_ids_csv: str,
    az_list: list,
) -> list[ec2.ISubnet]:
    if count <= 0:
        return []
    subnets: list[ec2.ISubnet] = []
    for i in range(count):
        subnet_id = cdk.Fn.select(i, cdk.Fn.split(",", subnet_ids_csv))
        az = cdk.Fn.select(i, az_list)
        subnets.append(
            ec2.Subnet.from_subnet_attributes(
                scope,
                f"{id_prefix}{i}",
                subnet_id=subnet_id,
                availability_zone=az,
            )
        )
    return subnets


class EksStack(cdk.NestedStack):
    """EKS cluster in the VPC from NetworkStack; optional EKS Auto Mode and managed node groups."""

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        config: AppConfig,
        vpc_id: str,
        availability_zones: str,
        availability_zones_count: int,
        public_subnet_ids: str,
        private_subnet_ids: str,
        public_subnet_count: int,
        private_subnet_count: int,
        **kwargs,
    ) -> None:
        params: dict[str, str] = {
            "VpcId": vpc_id,
            "AvailabilityZones": availability_zones,
            "PublicSubnetIds": public_subnet_ids,
            "PrivateSubnetIds": private_subnet_ids,
        }
        super().__init__(scope, construct_id, parameters=params, **kwargs)

        for key, value in config.tags.items():
            Tags.of(self).add(key, value)

        vpc_id_param = cdk.CfnParameter(self, "VpcId", type="String")
        az_param = cdk.CfnParameter(self, "AvailabilityZones", type="String")
        public_subnet_ids_param = cdk.CfnParameter(self, "PublicSubnetIds", type="String")
        private_subnet_ids_param = cdk.CfnParameter(self, "PrivateSubnetIds", type="String")

        az_list = cdk.Fn.import_list_value(az_param.value_as_string, availability_zones_count)

        vpc = ec2.Vpc.from_vpc_attributes(
            self,
            "Vpc",
            vpc_id=vpc_id_param.value_as_string,
            availability_zones=az_list,
        )

        public_subnets = _subnets_from_ids(
            self,
            "EksPublicSubnet",
            public_subnet_count,
            public_subnet_ids_param.value_as_string,
            az_list,
        )
        private_subnets = _subnets_from_ids(
            self,
            "EksPrivateSubnet",
            private_subnet_count,
            private_subnet_ids_param.value_as_string,
            az_list,
        )

        if not config.eks.name:
            raise ValueError("eks.name is required when eks.enabled is true")

        if not config.eks.auto_mode and not config.eks.node_groups:
            raise ValueError(
                "eks.node_groups must be non-empty when eks.auto_mode is false "
                "(or enable eks.auto_mode for EKS-managed compute)"
            )

        for ng in config.eks.node_groups:
            if ng.subnet_type == "private" and private_subnet_count == 0:
                raise ValueError(
                    f"node group '{ng.name}' uses subnet_type private but the VPC has no private subnets; "
                    "enable vpc.private_subnet in config"
                )
            if ng.subnet_type == "public" and public_subnet_count == 0:
                raise ValueError(
                    f"node group '{ng.name}' uses subnet_type public but the VPC has no public subnets; "
                    "enable vpc.public_subnet in config"
                )

        kubectl_layer = KubectlV35Layer(self, "KubectlLayer")

        eks_iam = EksIamRoles(
            self,
            "EksIamRoles",
            config=config.eks,
        )

        k8s_version = eks.KubernetesVersion.of(config.eks.kubernetes_version)

        control_plane_subnets = (
            private_subnets if private_subnets else public_subnets
        )
        if not control_plane_subnets:
            raise ValueError("VPC must have at least public or private subnets for the EKS control plane")

        enabled_log_types = config.eks.logging.enabled_types()

        self.cluster = eks.Cluster(
            self,
            "Cluster",
            cluster_name=config.eks.name,
            version=k8s_version,
            vpc=vpc,
            vpc_subnets=[ec2.SubnetSelection(subnets=control_plane_subnets)],
            default_capacity=0,
            kubectl_layer=kubectl_layer,
            endpoint_access=_endpoint_access_from_config(config.eks.resources_vpc_config),
            role=eks_iam.cluster_role,
            cluster_logging=enabled_log_types if enabled_log_types else None,
            service_ipv4_cidr=config.eks.service_ipv4_cidr if config.eks.service_ipv4_cidr else None,
        )

        for i, ae in enumerate(config.eks.access_entries):
            policy_name = (
                "AmazonEKSClusterAdminPolicy"
                if ae.cluster_access_policy == "admin"
                else "AmazonEKSClusterViewPolicy"
            )
            policy = eks.AccessPolicy.from_access_policy_name(
                policy_name,
                access_scope_type=eks.AccessScopeType.CLUSTER,
            )
            eks.AccessEntry(
                self,
                f"ClusterAccess{i}",
                cluster=self.cluster,
                principal=ae.principal_arn,
                access_policies=[policy],
            )

        cfn_cluster = _find_cfn_cluster(self)
        if cfn_cluster is not None:
            if config.eks.auto_mode:
                assert eks_iam.node_role is not None, "node_role must be set when auto_mode=True"
                cfn_cluster.compute_config = eks.CfnCluster.ComputeConfigProperty(
                    enabled=True,
                    node_pools=["general-purpose", "system"],
                    node_role_arn=eks_iam.node_role.role_arn,
                )
                cfn_cluster.storage_config = eks.CfnCluster.StorageConfigProperty(
                    block_storage=eks.CfnCluster.BlockStorageProperty(enabled=True),
                )
                cfn_cluster.kubernetes_network_config = eks.CfnCluster.KubernetesNetworkConfigProperty(
                    elastic_load_balancing=eks.CfnCluster.ElasticLoadBalancingProperty(enabled=True),
                )
            else:
                cfn_cluster.compute_config = eks.CfnCluster.ComputeConfigProperty(
                    enabled=False,
                )

        if not config.eks.auto_mode:
            for i, ng in enumerate(config.eks.node_groups):
                subnet_list = private_subnets if ng.subnet_type == "private" else public_subnets
                self.cluster.add_nodegroup_capacity(
                    f"NodeGroup{i}",
                    nodegroup_name=ng.name,
                    instance_types=[ec2.InstanceType(ng.instance_type)],
                    subnets=ec2.SubnetSelection(subnets=subnet_list),
                    min_size=ng.min_size,
                    max_size=ng.max_size,
                    desired_size=ng.desired_size,
                    disk_size=ng.disk_size,
                    labels=ng.labels or None,
                    node_role=eks_iam.node_role,
                )
