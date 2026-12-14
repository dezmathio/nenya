import logo32 from "../../../resources/nenya/nenya-32.png";

export function BrandLogo({ size = 32, className }: { size?: number; className?: string }) {
  return (
    <img
      src={logo32}
      width={size}
      height={size}
      alt=""
      className={className}
      draggable={false}
      style={{ imageRendering: "pixelated" }}
    />
  );
}
