"""GitHub Actions에서 실행하는 Oracle A1 서버 생성 재시도 스크립트."""

import os
import re
import sys


INSTANCE_NAME = "ai-server"
REQUIRED_ENV = (
    "OCI_USER",
    "OCI_FINGERPRINT",
    "OCI_TENANCY",
    "OCI_REGION",
    "OCI_KEY",
    "SSH_PUB",
)


def safe_message(message):
    """OCID를 가리고 외부 오류 메시지 길이를 제한한다."""
    sanitized = re.sub(r"ocid1\.[A-Za-z0-9._\-]+", "ocid1.***", str(message))
    for name in REQUIRED_ENV:
        secret = os.environ.get(name)
        if secret:
            sanitized = sanitized.replace(secret, "***")
    return sanitized[:200]


OCPU, MEMORY_GB = 2, 12  # Always Free A1 한도 (Oracle 공식 문서 기준)

# 다시 시도해도 해결되지 않는 오류: 워크플로를 멈추고 알린다
STOP_CODES = {
    "LimitExceeded",
    "QuotaExceeded",
    "NotAuthenticated",
    "NotAuthorizedOrNotFound",
    "InvalidParameter",
}


def write_output(name, value):
    output_file = os.environ.get("GITHUB_OUTPUT")
    if output_file:
        with open(output_file, "a", encoding="utf-8") as output:
            output.write(f"{name}={value}\n")


def set_found(found):
    write_output("found", "true" if found else "false")


def stop_with(message):
    """재시도해도 소용없는 오류: 메시지를 남기고 워크플로를 멈추게 한다."""
    message = safe_message(message)
    print(f"중단: {message}")
    write_output("stop", "true")
    write_output("stop_reason", message.replace("\n", " "))


def handle_service_error(error):
    code = getattr(error, "code", "") or ""
    status = getattr(error, "status", 0)
    text = getattr(error, "message", "") or ""
    if "capacity" in text.lower():
        print(f"자리 없음: {OCPU} OCPU/{MEMORY_GB}GB")
    elif status == 429 or code == "TooManyRequests":
        print("요청 과다(429): 다음 실행에서 다시 시도")
    elif code in STOP_CODES or status in (400, 401):
        stop_with(f"{status} {code}: {text}")
    else:
        print(safe_message(f"오류({status} {code}): {text}"))


def main():
    # 비밀값 앞뒤의 BOM·공백 제거 (PowerShell로 등록할 때 붙을 수 있음)
    for name in REQUIRED_ENV:
        if name in os.environ:
            os.environ[name] = os.environ[name].lstrip("﻿").strip() + ("\n" if name == "OCI_KEY" else "")
    missing = [name for name in REQUIRED_ENV if not os.environ.get(name)]
    if missing:
        print("환경 변수 누락: " + ", ".join(missing))
        return 1

    import oci

    config = {
        "user": os.environ["OCI_USER"],
        "fingerprint": os.environ["OCI_FINGERPRINT"],
        "tenancy": os.environ["OCI_TENANCY"],
        "region": os.environ["OCI_REGION"],
        "key_content": os.environ["OCI_KEY"],
    }
    oci.config.validate_config(config)
    compartment_id = config["tenancy"]
    options = {
        "retry_strategy": oci.retry.NoneRetryStrategy(),
        "timeout": (10, 60),
    }
    compute = oci.core.ComputeClient(config, **options)

    for instance in compute.list_instances(compartment_id=compartment_id).data:
        if instance.display_name == INSTANCE_NAME and instance.lifecycle_state not in (
            "TERMINATED",
            "TERMINATING",
        ):
            print(
                f"서버 생성 성공: {instance.display_name} "
                f"({instance.lifecycle_state}, {instance.shape})"
            )
            set_found(True)
            return 0

    network = oci.core.VirtualNetworkClient(config, **options)
    subnets = [
        subnet
        for subnet in network.list_subnets(compartment_id=compartment_id).data
        if not subnet.prohibit_public_ip_on_vnic
        and subnet.lifecycle_state == "AVAILABLE"
    ]
    if not subnets:
        print("오류: 공용 서브넷을 찾지 못함")
        set_found(False)
        return 0

    availability_domain = oci.identity.IdentityClient(
        config, **options
    ).list_availability_domains(compartment_id).data[0].name
    images = compute.list_images(
        compartment_id,
        operating_system="Canonical Ubuntu",
        operating_system_version="24.04",
        shape="VM.Standard.A1.Flex",
        sort_by="TIMECREATED",
    ).data
    if not images:
        print("오류: Ubuntu 24.04 ARM 이미지를 찾지 못함")
        set_found(False)
        return 0

    ocpu, memory = OCPU, MEMORY_GB
    details = oci.core.models.LaunchInstanceDetails(
        compartment_id=compartment_id,
        availability_domain=availability_domain,
        display_name=INSTANCE_NAME,
        shape="VM.Standard.A1.Flex",
        shape_config=oci.core.models.LaunchInstanceShapeConfigDetails(
            ocpus=ocpu, memory_in_gbs=memory
        ),
        source_details=oci.core.models.InstanceSourceViaImageDetails(
            image_id=images[0].id
        ),
        create_vnic_details=oci.core.models.CreateVnicDetails(
            subnet_id=subnets[0].id, assign_public_ip=True
        ),
        metadata={"ssh_authorized_keys": os.environ["SSH_PUB"].strip()},
    )

    try:
        instance = compute.launch_instance(details).data
        print(
            f"생성 요청 성공: {ocpu} OCPU/{memory}GB "
            f"({instance.lifecycle_state}) - 다음 실행에서 확인"
        )
    except oci.exceptions.ServiceError as error:
        handle_service_error(error)
    set_found(False)
    return 0


if __name__ == "__main__":
    try:
        exit_code = main()
    except Exception as error:
        if type(error).__name__ == "ServiceError":
            # 서버 목록 조회 등에서 난 인증·권한 오류도 같은 규칙으로 처리
            handle_service_error(error)
        elif type(error).__name__ in ("InvalidConfig", "InvalidKeyFilePath", "InvalidPrivateKey"):
            stop_with(f"설정 오류({type(error).__name__}): {error}")
        else:
            print(safe_message(f"오류({type(error).__name__}): {error}"))
        set_found(False)
        exit_code = 0
    sys.exit(exit_code)
