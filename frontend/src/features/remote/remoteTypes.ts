/** Remote の画面（携帯・1360px 未満の一覧と、PC の机）が共に使う型。 */
export interface Connection {
  id: number;
  name: string;
  protocol: string;
  host: string;
  port: number;
  username: string;
  has_password: boolean;
  is_self: boolean;
}

export interface RemoteStatus {
  guacd_available: boolean;
  guacd_install?: string;
  self_connection_configured: boolean;
  self_connection_available: boolean | null;
  self_connection_protocol: string | null;
  self_connection_port: number | null;
  recovery_hint: string | null;
}

export const PROTO_LABEL: Record<string, string> = { rdp: "RDP", vnc: "VNC", ssh: "SSH" };
