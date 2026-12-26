/** 設定 › AI の使い方 › AI チーム。Nexarch の歯車と同じ部品（NexarchSettings）を置き、同じシートを開く。 */
import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { useNavigate } from "react-router-dom";
import { fetchClis } from "../../api/commander";
import { useExpert } from "../../components/ExpertSwitch";
import { AccountsSheet } from "./AccountsSheet";
import { AutoRestoreSheet } from "./AutoRestoreSheet";
import { NexarchSettings } from "./NexarchSettings";
import { GlobalResumeMessageSheet } from "./ResumeMessageSheet";
import { TeamDefaultsSheet } from "./TeamRoles";

export default function NexarchDefaultsPanel() {
  const expert = useExpert();
  const navigate = useNavigate();
  const { data: clis = [] } = useQuery({ queryKey: ["commander-clis"], queryFn: fetchClis });
  const [sheet, setSheet] = useState<"" | "accounts" | "resume" | "restore" | "defaults">("");
  const close = () => setSheet("");
  return <>
    <NexarchSettings expert={expert} open={{
      accounts: () => setSheet("accounts"), resume: () => setSheet("resume"), restore: () => setSheet("restore"),
      teamDefaults: () => setSheet("defaults"), runpod: () => navigate("/settings/runpod"),
    }} />
    {sheet === "accounts" && <AccountsSheet clis={clis} onClose={close} />}
    {sheet === "resume" && <GlobalResumeMessageSheet onClose={close} />}
    {sheet === "restore" && <AutoRestoreSheet onClose={close} />}
    {sheet === "defaults" && <TeamDefaultsSheet expert={expert} onClose={close} />}
  </>;
}
