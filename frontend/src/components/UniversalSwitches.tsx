"use client";

import { useState } from "react";
import {
  ROSTER,
  PROPS,
  partnerLenders,
  lenderProducts,
  type SwitchDef,
  uid,
} from "@/lib/prd";
import { postJSON } from "@/lib/api";

interface Props {
  switches: SwitchDef[];
  onChangeSwitches: (next: SwitchDef[]) => void;
  showToast: (msg: string, crit?: boolean) => void;
}

export default function UniversalSwitches({
  switches,
  onChangeSwitches,
  showToast,
}: Props) {
  const partnerList = Object.keys(ROSTER);

  const [partner, setPartner] = useState<string>(partnerList[0] || "MoneyView");
  const [lender, setLender] = useState<string>("ANY");
  const [product, setProduct] = useState<string>("ANY");
  const [prop, setProp] = useState<string>("ANY");

  const availableLenders = partner ? partnerLenders(partner) : [];
  const availableProducts =
    partner && lender !== "ANY" ? lenderProducts(partner, lender) : [];

  const handlePartnerChange = (p: string) => {
    setPartner(p);
    setLender("ANY");
    setProduct("ANY");
  };

  const handleLenderChange = (l: string) => {
    setLender(l);
    setProduct("ANY");
  };

  const addSwitch = async () => {
    if (!partner) {
      showToast("Partner is required", true);
      return;
    }
    const newSwitch: SwitchDef = {
      id: uid("sw"),
      partner,
      lender: lender === "ANY" ? null : lender,
      product: product === "ANY" ? null : product,
      prop: prop === "ANY" ? null : prop,
      on: true,
    };
    const next = [...switches, newSwitch];
    onChangeSwitches(next);
    try {
      await postJSON("/api/switches", { switches: next });
      showToast(`Added kill switch for ${partner}`);
    } catch (err: unknown) {
      showToast((err as Error).message || "Failed to update switches", true);
    }
  };

  const toggleSwitch = async (id: string) => {
    const next = switches.map((s) => (s.id === id ? { ...s, on: !s.on } : s));
    onChangeSwitches(next);
    try {
      await postJSON("/api/switches", { switches: next });
    } catch {
      /* ignore */
    }
  };

  const deleteSwitch = async (id: string) => {
    const next = switches.filter((s) => s.id !== id);
    onChangeSwitches(next);
    try {
      await postJSON("/api/switches", { switches: next });
      showToast("Switch removed");
    } catch {
      /* ignore */
    }
  };

  return (
    <div className="panel">
      <div className="switch-form" id="switchForm">
        <div className="swf">
          <label>
            Partner <span className="req">*</span>
          </label>
          <select
            value={partner}
            onChange={(e) => handlePartnerChange(e.target.value)}
          >
            {partnerList.map((p) => (
              <option key={p} value={p}>
                {p}
              </option>
            ))}
          </select>
        </div>

        <div className="swf">
          <label>Lender</label>
          <select
            value={lender}
            onChange={(e) => handleLenderChange(e.target.value)}
          >
            <option value="ANY">any lender</option>
            {availableLenders.map((l) => (
              <option key={l} value={l}>
                {l}
              </option>
            ))}
          </select>
        </div>

        <div className="swf">
          <label>Product</label>
          <select
            value={product}
            onChange={(e) => setProduct(e.target.value)}
          >
            <option value="ANY">any product</option>
            {availableProducts.map((pr) => (
              <option key={pr} value={pr}>
                {pr}
              </option>
            ))}
          </select>
        </div>

        <div className="swf">
          <label>Propensity</label>
          <select value={prop} onChange={(e) => setProp(e.target.value)}>
            <option value="ANY">any propensity</option>
            {PROPS.filter((pr) => pr !== "ANY").map((pr) => (
              <option key={pr} value={pr}>
                {pr}
              </option>
            ))}
          </select>
        </div>

        <button
          type="button"
          className="btn warm"
          onClick={addSwitch}
          style={{ height: 34 }}
        >
          + Add universal switch
        </button>
      </div>

      <div className="switch-list" id="switchList">
        {switches.length === 0 ? (
          <div className="audit-caption">
            No universal kill-switches active. All constituents will follow cohort routing rules.
          </div>
        ) : (
          switches.map((s) => (
            <div
              key={s.id}
              className={`sw-item ${!s.on ? "sw-inactive" : ""}`}
            >
              <div className="sw-label">
                <span className="sw-pp">{s.partner}</span>
                {s.lender ? ` : ${s.lender}` : ""}
                {s.product ? ` : ${s.product}` : ""}
                {s.prop ? ` (${s.prop})` : ""}
              </div>
              <div
                className={`toggle ${s.on ? "on" : ""}`}
                onClick={() => toggleSwitch(s.id)}
                title="Toggle switch"
              />
              <span className="sw-state">{s.on ? "OFF Everywhere" : "Inactive"}</span>
              <button
                type="button"
                className="mini danger"
                onClick={() => deleteSwitch(s.id)}
                title="Remove switch"
              >
                ×
              </button>
            </div>
          ))
        )}
      </div>
    </div>
  );
}
