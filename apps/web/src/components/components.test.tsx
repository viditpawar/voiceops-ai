import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { IncidentStatusBadge, OutcomeBadge, SeverityBadge, SloBadge } from "./status";
import { StatTile } from "./ui";

describe("status badges", () => {
  it("always carry a text label, never color alone", () => {
    render(
      <>
        <OutcomeBadge outcome="failed" />
        <SeverityBadge severity="critical" />
        <IncidentStatusBadge status="acknowledged" />
        <SloBadge sli={0.88} target={0.9} />
        <SloBadge sli={null} target={0.9} />
      </>,
    );
    expect(screen.getByText("Failed")).toBeInTheDocument();
    expect(screen.getByText("Critical")).toBeInTheDocument();
    expect(screen.getByText("Acknowledged")).toBeInTheDocument();
    expect(screen.getByText("Below target")).toBeInTheDocument();
    expect(screen.getByText("No data")).toBeInTheDocument();
  });
});

describe("StatTile", () => {
  it("renders label, value and detail", () => {
    render(<StatTile label="Calls" value="283" detail="0 active now" />);
    expect(screen.getByText("Calls")).toBeInTheDocument();
    expect(screen.getByText("283")).toBeInTheDocument();
    expect(screen.getByText("0 active now")).toBeInTheDocument();
  });
});
