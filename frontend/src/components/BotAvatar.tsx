type BotAvatarProps = {
  size?: 'small' | 'large'
  animated?: boolean
}

function BotAvatar({ size = 'large', animated = false }: BotAvatarProps) {
  return (
    <div
      className={`bot-avatar bot-avatar--${size}${animated ? ' bot-avatar--animated' : ''}`}
      aria-hidden="true"
    >
      <span className="bot-avatar__antenna" />
      <span className="bot-avatar__ear bot-avatar__ear--left" />
      <span className="bot-avatar__ear bot-avatar__ear--right" />
      <span className="bot-avatar__face">
        <span className="bot-avatar__eyes">
          <span />
          <span />
        </span>
        <span className="bot-avatar__smile" />
      </span>
    </div>
  )
}

export default BotAvatar
